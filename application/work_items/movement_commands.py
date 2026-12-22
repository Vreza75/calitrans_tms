"""Approve a persisted booking draft as an atomic set of child loads."""
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from application.auth.models import AuthenticatedActor
from application.auth.current import authorize_current
from application.auth.permissions import Permission, require_permission
from application.exceptions import ConflictError, NotFoundError, ValidationError
from application.work_items.email_matching import (
    EMAIL_INTAKE_SOURCES,
    authority_matches,
    customer_key,
    require_email_load_match,
    resolve_customer_authority,
    review_reason,
)
from db_client import DispatchDatabaseClient, transaction
from services.workflow_constants import normalize_service_flow
from utils.text_helpers import safe_str


@dataclass(frozen=True)
class MovementApproval:
    load_ids_by_slot: dict[int, int]
    created_load_ids: tuple[int, ...]


# First-approval eligibility is an explicit allowlist of the pending lifecycle
# states that the existing Inbox workflow actually persists. Anything else -
# completed, closed, archived, attached, exported, quote/order created,
# cancelled, rejected, duplicate, blank or unrecognised - fails closed.
#
# order_intake_drafts.draft_status writers: database default
# 'Awaiting Document Parse'; draft upsert 'Needs Details'/'Ready To Create';
# dispatcher save 'Ready for Order Review'/'Needs Details'; customer reply
# 'Pending Review'; outbound reply 'Waiting Customer'. Completed: single-load
# 'Created' and this command's 'Container Work Orders Created'.
ELIGIBLE_DRAFT_STATUSES = frozenset({
    "Awaiting Document Parse", "Needs Details", "Ready To Create",
    "Ready for Order Review", "Pending Review", "Waiting Customer",
})
# request_stage writers: 'New Booking', 'Pending Order Reply', 'Dispatcher
# Confirmed Draft', and 'Initial Order Request' - the Inbox email view's
# draft merge for a non-reply email, which also runs on a dispatcher-confirmed
# draft when its original email is viewed again (pending); 'Order Created',
# 'Container Work Orders Created' (completed). A null stage predates request
# staging and stays eligible. Stage never substitutes for confirmation: the
# dispatcher_confirmed_at and quantity checks still apply.
ELIGIBLE_DRAFT_STAGES = frozenset({
    None, "New Booking", "Initial Order Request", "Pending Order Reply", "Dispatcher Confirmed Draft",
})
# 'Synced' is what Operations Inbox email sync persists for every message;
# the rest are services/order_intake.INTAKE_STATUSES minus 'Created Load',
# 'Duplicate' and 'Rejected' (the three get_intake_queue excludes as done).
# Outbound sent copies are also 'Synced' but persist review_status 'Closed'.
ELIGIBLE_INTAKE_STATUSES = frozenset({
    "Synced", "Needs Review", "Ready to Create Load", "Needs Customer Info", "Needs Appointment",
})
# Open review states. INBOX_TERMINAL_REVIEW_STATUSES ('Order Created',
# 'Attached', 'Quote Created', 'Order Cancelled', 'Closed') and the legacy
# 'Archived'/'Exported' values are all outside this set.
ELIGIBLE_REVIEW_STATUSES = frozenset({
    "Open", "Needs Review", "Waiting on Customer", "Waiting Customer",
})

# Request types that represent a confirmed new booking, exactly as persisted.
# 'New Booking' is written by email-sync triage (KNOWN_REQUEST_TYPES), the
# classification writer and the Inbox true-new-booking correction; the Inbox
# render path persists 'Pending Order Reply' when a customer reply is merged
# into the pending draft. Every other value - quotes, cancellations, updates,
# billing, documents, blank, case variants and UI-only routing labels such as
# 'Pending Order Draft' that no writer persists - fails closed. The command
# reads only persisted classification, never caller- or UI-derived types.
ELIGIBLE_REQUEST_TYPES = frozenset({"New Booking", "Pending Order Reply"})

APPROVED_DRAFT_STATUS = "Container Work Orders Created"
APPROVED_INTAKE_STATUS = "Created Load"
APPROVED_REVIEW_STATUS = "Order Created"


def _require_eligible(value, allowed, label):
    if value is None and None in allowed:
        return
    cleaned = safe_str(value).strip()
    if cleaned not in allowed:
        raise ConflictError(f"{label} '{cleaned}' is not eligible for approval.")


def approve_container_movements(
    *, actor: AuthenticatedActor, intake_id: int, conversation_key: str, expected_quantity: int,
) -> MovementApproval:
    require_permission(actor, Permission.WORK_ITEM_MANAGE)
    try:
        with transaction() as conn:
            authorize_current(conn, actor, Permission.WORK_ITEM_MANAGE)  # LC-01B.1
            draft = conn.execute(text("""
                select * from order_intake_drafts where conversation_key = :group for update
            """), {"group": conversation_key}).mappings().one_or_none()
            if draft is None:
                raise NotFoundError("Booking draft not found.")
            intake = conn.execute(text("""
                select id, case_id, source, source_subject, source_sender, raw_text, conversation_key, filename,
                       file_path, parsed_data, intake_status, review_status, linked_load_id, matched_load_id,
                       request_type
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
    quantity = draft["container_qty"]
    if not draft["dispatcher_confirmed_at"] or quantity is None or quantity != expected_quantity:
        raise ConflictError("Confirm the current movement quantity before approving the booking.")
    if not (1 <= quantity <= 10):
        raise ValidationError("Approved movement count must be between 1 and 10.")

    intake_id = intake["id"]
    group = draft["conversation_key"]
    existing = conn.execute(text("""
        select id, source_intake_id, source_movement_slot, parent_booking_key, container_sequence, container_total
        from loads where source_intake_id = :intake or parent_booking_key = :group
        order by source_movement_slot
    """), {"intake": intake_id, "group": group}).mappings().all()
    if existing:
        return _verify_exact_retry(intake, draft, existing, quantity)

    _require_first_approval_eligible(conn, intake, draft)

    if intake_id not in (draft["created_from_intake_id"], draft["last_intake_id"]):
        raise ConflictError("Intake does not belong to the booking draft.")
    if intake["conversation_key"] and intake["conversation_key"] != group:
        raise ConflictError("Intake has a different booking group.")
    parsed = intake["parsed_data"]
    if isinstance(parsed, dict):
        evidence = safe_str(parsed.get("Booking Number"))
        if evidence and evidence.casefold() != safe_str(draft["booking_number"]).casefold():
            raise ConflictError(OWNERSHIP_MISMATCH)
    _require_customer_ownership(conn, intake, draft)

    required = ("customer", "booking_number", "service_flow", "container_size")
    if any(not safe_str(draft[key]) for key in required):
        raise ValidationError("Customer, booking number, service flow and container size are required.")
    flow = normalize_service_flow(draft["service_flow"], default="")
    if not flow:
        raise ValidationError("Unsupported service flow.")

    # EI-1A: re-evaluate the persisted email evidence for this intake under
    # the same locks. Creating new movements requires a successful no-match:
    # conflicting booking labels, an existing/ambiguous/customer-mismatched
    # load, unresolved customer evidence or an unavailable lookup all stop
    # here with zero writes. Exact retries return above and never look up.
    evidence = {"Customer": draft["customer"], "Booking Number": draft["booking_number"]}
    if safe_str(draft["reference_number"]):
        evidence["Reference Number"] = draft["reference_number"]
    authorized_customer = require_email_load_match(conn, intake_id, approved_fields=evidence)

    by_slot = {}
    client = DispatchDatabaseClient()
    for slot in range(1, quantity + 1):
        created = client.add_row(
            {
                "TYPE": flow,
                "Booking Number": draft["booking_number"],
                "Reference Number": draft["reference_number"],
                "Customer": authorized_customer if authorized_customer is not None else draft["customer"],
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


def _verify_exact_retry(intake, draft, existing, quantity):
    """Return the committed mapping only when every persisted pointer agrees.

    Any foreign, partial, legacy or drifted state is rejected with zero writes:
    the slot set, immutable movement identity, approved plan size and the
    singular representative pointers on the intake and draft must all match
    the original approval exactly."""
    intake_id = intake["id"]
    group = draft["conversation_key"]
    slots = set(range(1, quantity + 1))
    by_slot = {}
    for row in existing:
        slot = row["source_movement_slot"]
        if (row["source_intake_id"] != intake_id or row["parent_booking_key"] != group
                or slot not in slots or row["container_sequence"] != slot
                or row["container_total"] != quantity or slot in by_slot):
            raise ConflictError("Booking group or intake already belongs to a different approval.")
        by_slot[slot] = row["id"]
    if set(by_slot) != slots:
        raise ConflictError("Incomplete or legacy booking approval requires review.")

    first = by_slot[1]
    committed = (
        intake["linked_load_id"] == first
        and intake["matched_load_id"] == first
        and safe_str(intake["intake_status"]).strip() == APPROVED_INTAKE_STATUS
        and safe_str(intake["review_status"]).strip() == APPROVED_REVIEW_STATUS
        and intake["conversation_key"] == group
        and draft["created_load_id"] == first
        and draft["containers_created"] == quantity
        and safe_str(draft["draft_status"]).strip() == APPROVED_DRAFT_STATUS
    )
    if not committed:
        raise ConflictError(
            "Saved movements do not match the committed approval state; the booking requires review."
        )
    return MovementApproval(dict(sorted(by_slot.items())), ())


def _require_first_approval_eligible(conn, intake, draft):
    """Request-type and lifecycle allowlists plus existing-association protection."""
    _require_eligible(intake["request_type"], ELIGIBLE_REQUEST_TYPES, "Originating intake request type")
    # The draft's recorded origin and latest-message intakes must agree: a
    # booking whose source was reclassified as a quote, or whose latest
    # message is a cancellation, cannot be approved from another intake.
    related = sorted(
        {draft["created_from_intake_id"], draft["last_intake_id"]} - {None, intake["id"]}
    )
    if related:
        rows = conn.execute(text("""
            select id, request_type from order_intake
            where id = any(:ids) order by id for share
        """), {"ids": related}).mappings().all()
        if len(rows) != len(related):
            raise ConflictError("Booking draft source intake is missing; the booking requires review.")
        for row in rows:
            _require_eligible(
                row["request_type"], ELIGIBLE_REQUEST_TYPES, f"Booking draft source intake {row['id']} request type",
            )
    _require_eligible(draft["draft_status"], ELIGIBLE_DRAFT_STATUSES, "Booking draft status")
    _require_eligible(draft["request_stage"], ELIGIBLE_DRAFT_STAGES, "Booking draft stage")
    _require_eligible(intake["intake_status"], ELIGIBLE_INTAKE_STATUSES, "Originating intake status")
    _require_eligible(intake["review_status"], ELIGIBLE_REVIEW_STATUSES, "Originating intake review status")

    # Never overwrite an existing intake-to-load relationship.
    for column in ("linked_load_id", "matched_load_id"):
        if intake[column] is not None:
            raise ConflictError(
                f"Originating intake is already linked to load {intake[column]}; the booking requires review."
            )
    if draft["created_load_id"] is not None or draft["containers_created"]:
        raise ConflictError("Booking draft already references created loads; the booking requires review.")
    attached = conn.execute(text("""
        select load_id from load_communications
        where intake_id = :intake and load_id is not null limit 1
    """), {"intake": intake["id"]}).scalar_one_or_none()
    if attached is not None:
        raise ConflictError(
            f"Originating intake already has load communications for load {attached}; the booking requires review."
        )


OWNERSHIP_MISMATCH = "Intake ownership evidence differs from the confirmed draft."


def _require_customer_ownership(conn, intake, draft) -> None:
    """The intake's customer must belong to the confirmed draft.

    Email intakes use the shared authoritative customer resolution (the same
    one require_email_load_match uses): contradictory explicit labels block;
    a verified label or a current server-side confirmation must equal the
    draft customer; without either, a weak sender-derived value that differs
    from the draft is still rejected, and the EI-1A guard later rejects the
    unconfirmed or stale case. Other sources keep the parsed comparison.
    """
    draft_customer = customer_key(draft["customer"])
    if intake["source"] in EMAIL_INTAKE_SOURCES:
        authority = resolve_customer_authority(conn, intake)
        if authority.basis in {"conflicting_customer", "customer_ambiguous", "lookup_unavailable"}:
            raise ConflictError(review_reason(authority.basis))
        if authority.customer is not None:
            # A confirmed customer is compared with its master record by ID,
            # in PostgreSQL; so is a verified label (resolved from its raw spelling).
            if not authority_matches(conn, authority, draft["customer"]):
                raise ConflictError(OWNERSHIP_MISMATCH)
            return
        if authority.evidence.customer and customer_key(authority.evidence.customer) != draft_customer:
            raise ConflictError(OWNERSHIP_MISMATCH)
        return
    parsed = intake["parsed_data"]
    if isinstance(parsed, dict):
        evidence = safe_str(parsed.get("Customer"))
        if evidence and evidence.casefold() != safe_str(draft["customer"]).casefold():
            raise ConflictError(OWNERSHIP_MISMATCH)

