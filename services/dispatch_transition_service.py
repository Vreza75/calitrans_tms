from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

from db_client import DispatchDatabaseClient, transaction
from services.dispatch_stages import CANCELLED_STATUS, COMPLETION_STATUS, validate_transition
from services.workflow_constants import normalize_service_flow

if TYPE_CHECKING:
    from application.auth.models import AuthenticatedActor


def _load_row_for_update(load_id: int, *, conn) -> dict | None:
    """Read the load row locked (`SELECT ... FOR UPDATE`) inside the same
    transaction/connection the rest of apply_transition writes through.

    Phase 1 correction (Codex finding): the row used to be read via a
    separate, unlocked read_df() call *before* the transaction opened, so
    the status validate_transition() checked against could already be
    stale by the time the write happened - two dispatchers racing to
    transition the same load could both pass validation against the same
    pre-transition status. Locking the row here blocks a second concurrent
    apply_transition() on the same load_id until this one commits or rolls
    back, so the status it validates against is guaranteed current."""
    row = conn.execute(
        text(
            """
            select id as _row_id, type as "TYPE", status as "Status",
                   driver_name as "Driver Name", truck_assigned as "Truck Assigned",
                   chassis as "Chassis",
                   port as "Port", warehouse as "Warehouse",
                   empty_return_location, dispatcher_notes as "Dispatcher Notes",
                   coalesce(closeout_stage, 'Not Started') as closeout_stage
            from loads
            where id = :load_id
            for update
            """
        ),
        {"load_id": load_id},
    ).mappings().first()
    return dict(row) if row is not None else None


def _update_load(load_id: int, updates: dict, *, conn, actor_display_name: str = "dispatcher") -> None:
    from application.assignments.flags import owner_operator_features_enabled
    if owner_operator_features_enabled():
        from db_client import _CANONICAL_DISPATCH_WRITE
        DispatchDatabaseClient().update_row_fields(load_id, updates, conn=conn, created_by=actor_display_name,
                                                   _dispatch_write_token=_CANONICAL_DISPATCH_WRITE)
    else:
        DispatchDatabaseClient().update_row_fields(load_id, updates, conn=conn, created_by=actor_display_name)


def _set_closeout_stage(load_id: int, closeout_stage: str, *, conn) -> None:
    conn.execute(
        text("update loads set closeout_stage = :closeout_stage where id = :load_id"),
        {"load_id": load_id, "closeout_stage": closeout_stage},
    )


def _insert_assignment_audit(
    load_id: int, current_status: str, notes: str, *, conn, actor_display_name: str = "dispatcher"
) -> None:
    """Driver/truck assignment gets its own status_events row, distinct
    from the status-change row — old_status == new_status == the load's
    status at the time of assignment, so this reads clearly as an
    assignment event rather than a fake status transition.

    `actor_display_name` defaults to the pre-existing literal "dispatcher"
    for any caller that doesn't pass it (zero behavior change) -
    application.loads.commands.transition_load passes the real
    AuthenticatedActor.actor identity, so this no longer misrepresents a
    manager/admin/API-originated transition as generically "dispatcher"."""
    conn.execute(
        text(
            """
            insert into status_events (load_id, old_status, new_status, notes, created_by)
            values (:load_id, :status, :status, :notes, :created_by)
            """
        ),
        {"load_id": load_id, "status": current_status, "notes": notes, "created_by": actor_display_name},
    )


def apply_transition(
    load_id: int,
    new_status: str | None,
    *,
    note: str = "",
    driver: str | None = None,
    truck: str | None = None,
    chassis: str | None = None,
    override: bool = False,
    override_reason: str = "",
    actor_display_name: str = "dispatcher",
    expected_driver: str | None = None,
    expected_truck: str | None = None,
    expected_enrollment_id: int | None = None,
    expected_enrollment_version: int | None = None,
    actor: AuthenticatedActor | None = None,
    driver_id: int | None = None,
    planned_starts_at: str | None = None,
    planned_ends_at: str | None = None,
    appointment_at: str | None = None,
) -> dict:
    """Validate and apply an operational status transition for one load.

    Phase 10D-4 additions (plan Sec2.11), all additive and backward
    compatible - a caller that never passes `driver_id`/`actor` gets
    byte-identical behavior to every prior phase:

    `chassis` is a plain passthrough, written/audited the same way as
    driver/truck - it carries no owner-operator safeguard logic at all
    (chassis/container tracking is Phase 10G, RESOLVED-7); it exists
    here only so pages_app/dispatch_board.py's retired
    update_dispatch_assignment call site has a replacement that doesn't
    lose its third field.

    `driver_id`/`planned_starts_at`/`planned_ends_at`/`appointment_at`
    (with `actor`, required together with `driver_id` to attempt this
    path at all) resolve the driver to their current enrollment and
    attempt application.assignments.commands.create_assignment INSIDE
    this same transaction, before any loads/status write - an
    ineligible driver or an overlapping/already-outstanding window
    raises (ValidationError/ConflictError), rolling back this entire
    call, no row written, exactly as Sec2.11 requires. Only attempted
    when application.assignments.flags.owner_operator_features_enabled()
    is true - the flag defaults off, so this is inert in every
    environment until explicitly turned on. `driver_id` without `actor`
    (or vice versa) is a caller error, not a silent no-op - see the
    ValidationError raised below.

    This is the only function allowed to change loads.status going
    forward. Driver/truck assignment (when provided) is written and
    audited as its own event, separate from the status-change event —
    assignment is data, not a board stage.

    The row read, transition validation, and all writes now happen inside
    one transaction with the row locked FOR UPDATE (see
    _load_row_for_update) - validation can no longer run against a status
    a concurrent transition is about to change out from under it.

    `new_status=None` means "assignment only, no status change requested"
    (api/routers/loads.py's assign_driver_endpoint - a caller that only
    wants to attach a driver/truck has no business supplying a status at
    all). The status reapplied in that case is always the one just read
    under this same row lock, never a value the caller read earlier and
    handed back - a caller-supplied status here would be racy: read
    outside this lock, then handed back after another transition could
    have already moved the row on, and validate_transition would reject
    it as a spurious "backward" move instead of the assignment-only
    caller getting a clean result.

    `actor_display_name` (default "dispatcher", the pre-existing
    hardcoded literal - zero behavior change for any caller that doesn't
    pass it) is recorded as created_by on every status_events/loads audit
    row this call writes - application.loads.commands.transition_load
    (the sole application-command entry point into this function) passes
    the real authenticated actor's identity, so a manager/admin/API-
    originated transition no longer misrepresents itself as "dispatcher"
    in the audit trail. This function itself stays framework-neutral -
    it takes a plain string, not an AuthenticatedActor/Streamlit/HTTP
    object.

    `expected_driver`/`expected_truck` (P1 fix) are optional - when
    provided, each is compared against the matching field on the row as
    read under this same FOR UPDATE lock (`existing_driver`/
    `existing_truck` below). A mismatch means another write already
    changed that field between when the caller loaded the load and when
    this call acquired the lock, so the write is refused (`ok: False`,
    surfaced by the caller as a 409) instead of silently overwriting a
    concurrent dispatcher's assignment - this is the exact "two
    dispatchers racing on the same load" scenario the row lock already
    protects status-transition validation against (see
    _load_row_for_update's own docstring); this check closes the same
    race for assignment writes specifically. Deliberately compares
    against the *persisted assignment fields themselves*, not a
    timestamp/version column - the two values being compared (what the
    caller displayed vs. what the row now holds) are always plain
    strings round-tripped losslessly through JSON, with no datetime
    serialization/timezone ambiguity to get wrong.

    `new_status=None` (assignment-only) skips validate_transition's
    operational-stage/sequencing rules entirely (P1 fix): those rules
    exist to govern *transitions*, and an assignment-only call is not
    one - current_status is never changing. Without this, assigning a
    driver/truck to a load still sitting at a pre-dispatch status (New,
    Booking Verified, Hold/Need Info - none of which are members of
    SHARED_STAGES) was rejected as "not a valid operational status",
    even though no status change was ever requested. The one rule still
    enforced for assignment-only is the existing Completed/Cancelled
    immutability guard (unchanged from validate_transition's own rule)
    - an actual status transition's validation is completely untouched.
    """
    if override and not override_reason.strip():
        return {"ok": False, "reason": "An override requires a reason.", "status": "", "closeout_stage": ""}

    with transaction() as conn:
        row = _load_row_for_update(load_id, conn=conn)
        if row is None:
            return {"ok": False, "reason": f"Load {load_id} not found.", "status": "", "closeout_stage": ""}

        current_status = str(row.get("Status", "") or "New")
        closeout_stage = str(row.get("closeout_stage", "Not Started") or "Not Started")
        existing_driver = str(row.get("Driver Name", "") or "").strip()
        existing_truck = str(row.get("Truck Assigned", "") or "").strip()

        if expected_driver is not None and existing_driver != expected_driver.strip():
            return {
                "ok": False,
                "conflict_reason": "stale_assignment",
                "reason": "This load's driver assignment was changed by someone else. Refresh and try again.",
                "status": current_status,
                "closeout_stage": closeout_stage,
            }
        if expected_truck is not None and existing_truck != expected_truck.strip():
            return {
                "ok": False,
                "conflict_reason": "stale_assignment",
                "reason": "This load's truck assignment was changed by someone else. Refresh and try again.",
                "status": current_status,
                "closeout_stage": closeout_stage,
            }

        move_type = normalize_service_flow(str(row.get("TYPE", "")), default="Local Import")
        effective_new_status = new_status if new_status is not None else current_status

        effective_driver = driver.strip() if driver and driver.strip() else existing_driver
        effective_truck = truck.strip() if truck and truck.strip() else existing_truck
        has_origin = bool(str(row.get("Port", "") or row.get("Warehouse", "") or "").strip())
        empty_return_required = bool(str(row.get("empty_return_location", "") or "").strip())

        if new_status is None:
            if current_status in (COMPLETION_STATUS, CANCELLED_STATUS) and not override:
                ok, reason = False, f"Load is {current_status}; further operational status changes require an override."
            else:
                ok, reason = True, ""
        else:
            ok, reason = validate_transition(
                move_type,
                current_status,
                effective_new_status,
                has_driver=bool(effective_driver),
                has_truck=bool(effective_truck),
                has_origin=has_origin,
                empty_return_required=empty_return_required,
                override=override,
            )

        if not ok:
            return {
                "ok": False,
                "reason": reason,
                "status": current_status,
                "closeout_stage": closeout_stage,
            }

        from application.assignments import flags as _owner_operator_flags
        safeguards_enabled = _owner_operator_flags.owner_operator_features_enabled()
        if safeguards_enabled and (driver is not None or truck is not None) and driver_id is None:
            from application.exceptions import ValidationError
            raise ValidationError("driver_id and an explicit planned window are required for assignment.")

        if safeguards_enabled and new_status == CANCELLED_STATUS and conn.execute(
            text("select 1 from driver_assignments where load_id=:id and status in ('Proposed','Accepted')"),
            {"id": load_id},
        ).first():
            from application.exceptions import ValidationError
            raise ValidationError("Cancel the outstanding assignment before cancelling the load.")

        if driver_id is not None or actor is not None:
            if driver_id is None or actor is None:
                raise ValueError("driver_id and actor must both be supplied together, or neither.")
            if safeguards_enabled:
                from application.assignments.commands import create_assignment
                from application.exceptions import ConflictError, ValidationError

                identity = conn.execute(text("""
                    select d.driver_name, v.truck_number, e.id as enrollment_id, e.version as enrollment_version
                    from driver_enrollments e join drivers d on d.id=e.driver_id
                    join driver_vehicle_history v on v.enrollment_id=e.id
                        and v.ended_at is null and not v.ended_at_unknown
                    where e.driver_id=:driver_id and e.status='Active'
                    for update of e
                """), {"driver_id": driver_id}).first()
                expected = (expected_enrollment_id, expected_enrollment_version)
                if (expected_enrollment_id is None) != (expected_enrollment_version is None):
                    raise ValidationError("Supply both expected enrollment ID and version.")
                if expected_enrollment_id is not None and (
                    identity is None or expected != (identity.enrollment_id, identity.enrollment_version)
                ):
                    raise ConflictError(
                        "The selected driver's enrollment or current truck changed. Select the driver again.",
                        reason="assignment_identity_changed",
                    )
                if identity is None or not identity.truck_number:
                    raise ValidationError("Driver must have an active enrollment and current truck.")
                if driver is not None and driver.strip() != (identity.driver_name or '').strip():
                    raise ValidationError("Driver name does not match the selected driver.")
                if truck is not None and truck.strip() != identity.truck_number.strip():
                    raise ValidationError("Truck does not match the selected driver's current truck.")
                driver, truck = identity.driver_name, identity.truck_number

                create_assignment(
                    actor=actor,
                    driver_id=driver_id,
                    load_id=load_id,
                    planned_starts_at=planned_starts_at,
                    planned_ends_at=planned_ends_at,
                    appointment_at=appointment_at,
                    conn=conn,
                )
                # create_assignment has already written the canonical projection.
                existing_driver, existing_truck = driver.strip(), truck.strip()

        from services.dispatch_stages import SHARED_STAGES
        if (safeguards_enabled and new_status is not None and new_status != current_status
                and new_status in SHARED_STAGES and new_status != COMPLETION_STATUS):
            from application.compliance.queries import get_dispatch_eligibility
            from application.exceptions import ValidationError
            selected = conn.execute(text("""
                select e.id, e.driver_id, d.driver_name, v.truck_number from driver_assignments a
                join driver_enrollments e on e.id=a.enrollment_id
                join drivers d on d.id=e.driver_id
                join driver_vehicle_history v on v.enrollment_id=e.id
                    and v.ended_at is null and not v.ended_at_unknown
                where a.load_id=:load_id and a.status='Accepted' and e.status='Active'
                for update of e
            """), {"load_id": load_id}).first()
            if (selected is None or selected.driver_name.strip() != existing_driver
                    or (selected.truck_number or '').strip() != existing_truck
                    or (_owner_operator_flags.owner_operator_eligibility_enforced()
                        and (new_status in ("Ready to Dispatch", "En Route to Pickup")
                             or current_status not in SHARED_STAGES or current_status == "Ready to Dispatch")
                        and not get_dispatch_eligibility(selected.driver_id, conn=conn).eligible)):
                raise ValidationError("An accepted and eligible driver assignment is required for dispatch release.")

        assignment_updates = {}
        if driver and driver.strip() and driver.strip() != existing_driver:
            assignment_updates["Driver Name"] = driver.strip()
        if truck and truck.strip() and truck.strip() != existing_truck:
            assignment_updates["Truck Assigned"] = truck.strip()
        existing_chassis = str(row.get("Chassis", "") or "").strip()
        if chassis is not None and chassis.strip() != existing_chassis:
            assignment_updates["Chassis"] = chassis.strip()

        status_updates: dict = {"Status": effective_new_status}
        final_note = note.strip()
        if override:
            final_note = f"{final_note} [override: {override_reason.strip()}]".strip()
        if final_note:
            status_updates["Dispatcher Notes"] = final_note

        should_set_closeout = effective_new_status == COMPLETION_STATUS and closeout_stage == "Not Started"

        if assignment_updates:
            _update_load(load_id, assignment_updates, conn=conn, actor_display_name=actor_display_name)
            parts = []
            if "Driver Name" in assignment_updates:
                parts.append(f"Driver assigned: {assignment_updates['Driver Name']}")
            if "Truck Assigned" in assignment_updates:
                parts.append(f"Truck assigned: {assignment_updates['Truck Assigned']}")
            if "Chassis" in assignment_updates:
                parts.append(f"Chassis assigned: {assignment_updates['Chassis']}")
            _insert_assignment_audit(
                load_id, current_status, "; ".join(parts), conn=conn, actor_display_name=actor_display_name
            )
            _emit_load_assignment_changed_event(load_id, assignment_updates, conn=conn, actor=actor_display_name)

        _update_load(load_id, status_updates, conn=conn, actor_display_name=actor_display_name)

        if should_set_closeout:
            closeout_stage = "POD Needed"
            _set_closeout_stage(load_id, closeout_stage, conn=conn)

        if effective_new_status == COMPLETION_STATUS and current_status != COMPLETION_STATUS:
            from application.assignments import flags as _owner_operator_flags

            if _owner_operator_flags.owner_operator_features_enabled():
                from application.assignments.commands import complete_assignment_for_load

                complete_assignment_for_load(conn=conn, load_id=load_id, actor_display_name=actor_display_name)

        _emit_load_status_changed_event(
            load_id, old_status=current_status, new_status=effective_new_status, conn=conn, actor=actor_display_name
        )

    return {"ok": True, "reason": "", "status": effective_new_status, "closeout_stage": closeout_stage}


def _emit_load_status_changed_event(
    load_id: int, *, old_status: str, new_status: str, conn, actor: str
) -> None:
    """Phase 9 STEP 8: one load.status_changed event per real transition,
    recorded in the same transaction as the status write it describes
    (STEP 6) - a rolled-back transition never leaves a stray event, a
    committed one never commits without its event. Time-bucketed
    idempotency key: a retried transition request (double-click, client
    timeout+resubmit) collapses to one event; a later, genuinely separate
    transition to the same new_status gets its own."""
    from realtime.events import publish_event, time_bucketed_key

    publish_event(
        conn=conn,
        event_type="load.status_changed",
        aggregate_type="load",
        aggregate_id=str(load_id),
        idempotency_key=time_bucketed_key("load.status_changed", str(load_id), old_status, new_status),
        version=None,
        actor=actor,
        metadata={"old_status": old_status, "new_status": new_status},
    )


def _emit_load_assignment_changed_event(load_id: int, assignment_updates: dict, *, conn, actor: str) -> None:
    """Phase 9 STEP 8: driver/truck assignment is data, not a board stage
    (see apply_transition's docstring) - a separate event from
    load.status_changed so a client that only cares about assignment
    changes (e.g. a driver-facing view) doesn't have to special-case a
    status_changed event that happens to also carry assignment fields."""
    from realtime.events import publish_event, time_bucketed_key

    driver_name = assignment_updates.get("Driver Name", "")
    truck = assignment_updates.get("Truck Assigned", "")
    publish_event(
        conn=conn,
        event_type="load.assignment_changed",
        aggregate_type="load",
        aggregate_id=str(load_id),
        idempotency_key=time_bucketed_key("load.assignment_changed", str(load_id), driver_name, truck),
        version=None,
        actor=actor,
        metadata={k: v for k, v in {"driver_name": driver_name, "truck": truck}.items() if v},
    )
