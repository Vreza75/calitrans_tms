"""Approve a persisted booking draft as an atomic set of child loads."""
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from application.auth.models import AuthenticatedActor
from application.auth.permissions import Permission, require_permission
from application.exceptions import ConflictError, NotFoundError, ValidationError
from db_client import DispatchDatabaseClient, transaction
from services.workflow_constants import normalize_service_flow
from utils.text_helpers import safe_str


@dataclass(frozen=True)
class MovementApproval:
    load_ids_by_slot: dict[int, int]
    created_load_ids: tuple[int, ...]


# Lifecycle states that make a draft/intake ineligible for approval. Checked
# before any business write so a cancelled or rejected source can never
# produce child loads, even if it still carries a confirmed quantity.
_INELIGIBLE_DRAFT_STATUSES = {"cancelled"}
_INELIGIBLE_INTAKE_STATUSES = {"rejected", "duplicate"}
_INELIGIBLE_REVIEW_STATUSES = {"order cancelled"}


def approve_container_movements(
    *, actor: AuthenticatedActor, intake_id: int, conversation_key: str, expected_quantity: int,
) -> MovementApproval:
    require_permission(actor, Permission.WORK_ITEM_MANAGE)
    try:
        with transaction() as conn:
            draft = conn.execute(text("""
                select * from order_intake_drafts where conversation_key = :group for update
            """), {"group": conversation_key}).mappings().one_or_none()
            if draft is None:
                raise NotFoundError("Booking draft not found.")
            intake = conn.execute(text("""
                select id, case_id, source_subject, source_sender, conversation_key, filename, file_path,
                       parsed_data, intake_status, review_status
                from order_intake where id = :id for update
            """), {"id": intake_id}).mappings().one_or_none()
            if intake is None:
                raise NotFoundError("Originating intake not found.")
            return _approve_locked(conn, actor, intake, draft, expected_quantity)
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) == "idx_loads_parent_booking_container_sequence":
            raise ConflictError("Booking group already has an approved movement.") from exc
        raise


def _approve_locked(conn, actor, intake, draft, expected_quantity):
    if safe_str(draft["draft_status"]).strip().casefold() in _INELIGIBLE_DRAFT_STATUSES:
        raise ConflictError("Booking draft was cancelled and cannot be approved.")
    if safe_str(intake["intake_status"]).strip().casefold() in _INELIGIBLE_INTAKE_STATUSES:
        raise ConflictError("Originating intake is rejected or a duplicate and cannot be approved.")
    if safe_str(intake["review_status"]).strip().casefold() in _INELIGIBLE_REVIEW_STATUSES:
        raise ConflictError("Originating intake was cancelled and cannot be approved.")

    quantity = draft["container_qty"]
    if not draft["dispatcher_confirmed_at"] or quantity is None or quantity != expected_quantity:
        raise ConflictError("Confirm the current movement quantity before approving the booking.")
    if not (1 <= quantity <= 10):
        raise ValidationError("Approved movement count must be between 1 and 10.")

    intake_id = intake["id"]
    group = draft["conversation_key"]
    existing = conn.execute(text("""
        select id, source_intake_id, source_movement_slot, parent_booking_key, container_total
        from loads where source_intake_id = :intake or parent_booking_key = :group
        order by source_movement_slot
    """), {"intake": intake_id, "group": group}).mappings().all()
    slots = set(range(1, quantity + 1))
    by_slot = {}
    for row in existing:
        if (row["source_intake_id"] != intake_id or row["parent_booking_key"] != group
                or row["source_movement_slot"] not in slots or row["container_total"] != quantity):
            raise ConflictError("Booking group or intake already belongs to a different approval.")
        by_slot[row["source_movement_slot"]] = row["id"]
    if set(by_slot) == slots:
        return MovementApproval(by_slot, ())
    if existing or draft["containers_created"] or draft["created_load_id"]:
        raise ConflictError("Incomplete or legacy booking approval requires review.")

    if intake_id not in (draft["created_from_intake_id"], draft["last_intake_id"]):
        raise ConflictError("Intake does not belong to the booking draft.")
    if intake["conversation_key"] and intake["conversation_key"] != group:
        raise ConflictError("Intake has a different booking group.")
    parsed = intake["parsed_data"]
    if isinstance(parsed, dict):
        for label, key in (("Customer", "customer"), ("Booking Number", "booking_number")):
            evidence = safe_str(parsed.get(label))
            if evidence and evidence.casefold() != safe_str(draft[key]).casefold():
                raise ConflictError("Intake ownership evidence differs from the confirmed draft.")

    required = ("customer", "booking_number", "service_flow", "container_size")
    if any(not safe_str(draft[key]) for key in required):
        raise ValidationError("Customer, booking number, service flow and container size are required.")
    flow = normalize_service_flow(draft["service_flow"], default="")
    if not flow:
        raise ValidationError("Unsupported service flow.")

    client = DispatchDatabaseClient()
    for slot in range(1, quantity + 1):
        created = client.add_row(
            {
                "TYPE": flow,
                "Booking Number": draft["booking_number"],
                "Reference Number": draft["reference_number"],
                "Customer": draft["customer"],
                "Port": draft["full_return_terminal"] or draft["port_of_loading"],
                "Warehouse": draft["destination_warehouse"] or draft["empty_pickup_location"],
                "Address": draft["delivery_address"],
                "Full Return Terminal": draft["full_return_terminal"],
                "Document Cutoff": draft["document_cutoff"],
                "Delivery Need Date": draft["delivery_need_date"],
                "LFD": draft["lfd"],
                "Size": draft["container_size"],
                "Status": "New",
                "Dispatcher Notes": f"Created from booking draft {group}. Container {slot} of {quantity}.",
            },
            source_intake_id=intake_id, conn=conn, movement_slot=slot,
            booking_group=group, movement_total=quantity, movement_fields=draft,
            created_by=actor.actor,
        )
        if not created.created:
            raise ConflictError("Movement approval changed while creating the booking.")
        by_slot[slot] = created.id

    # The intake and draft still expose a singular representative pointer.
    first = by_slot[1]
    params = {"intake": intake_id, "group": group, "first": first, "quantity": quantity, "actor": actor.actor}
    conn.execute(text("""
        update order_intake set linked_load_id = :first, matched_load_id = :first,
            intake_status = 'Created Load', review_status = 'Order Created',
            request_type = 'New Booking', conversation_key = :group, reviewed_at = now(), reviewed_by = :actor
        where id = :intake
    """), params)
    if intake["file_path"] and intake["filename"] and Path(intake["file_path"]).exists():
        conn.execute(text("""
            insert into documents (load_id, document_type, filename, file_path, source)
            values (:first, 'load_order', :filename, :file_path, 'order_intake')
        """), {**params, "filename": intake["filename"], "file_path": intake["file_path"]})
    conn.execute(text("""
        insert into load_communications (
            load_id, intake_id, case_id, conversation_key, communication_type, direction,
            subject, sender, message_body
        ) values (:first, :intake, :case, :group, 'New Booking', 'inbound',
                  :subject, :sender, :body)
    """), {**params, "case": intake["case_id"], "subject": intake["source_subject"],
           "sender": intake["source_sender"], "body": f"Approved {quantity} container movements."})
    conn.execute(text("""
        update order_intake_drafts set containers_created = :quantity, created_load_id = :first,
            draft_status = 'Container Work Orders Created', request_stage = 'Container Work Orders Created'
        where conversation_key = :group
    """), params)
    return MovementApproval(by_slot, tuple(by_slot.values()))
