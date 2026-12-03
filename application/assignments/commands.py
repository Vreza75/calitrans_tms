from __future__ import annotations

"""Phase 10D-4 assignment lifecycle commands (plan Sec2.4/2.4a/2.4b).

Lock ordering (plan Sec2.4b, never reversed):
  0. loads row lock - acquired by apply_transition, or by a standalone
     create/accept/decline/cancel command before any enrollment lock.
  1. driver_enrollments row FOR UPDATE, by enrollment_id - create_assignment
     and accept_assignment only (decline/cancel/release touch only
     driver_assignments, a single resource, trivially order-safe).
  2/3. driver_compliance_items / compliance_item_types FOR SHARE, via
     application.compliance.queries.get_dispatch_eligibility(conn=...) -
     create_assignment and accept_assignment only (owner decision 7:
     acceptance re-checks eligibility too, not only proposal).
  4. driver_assignments - INSERT (create_assignment) or row FOR UPDATE
     by id (every lifecycle-transition command).

create_assignment/accept_assignment accept an optional `conn` so
apply_transition (services/dispatch_transition_service.py) can call them
inside its own already-open, already-row-0-locked transaction - the
assignment write and the loads write commit or roll back together, per
plan Sec2.11. Standalone callers (none exist yet outside apply_transition
as of this phase, but the shape is here for 10D-5/API use) get their own
transaction.

Preserves every certified Phase 10D-2/10D-3 safeguard unmodified: this
module never writes driver_enrollments/driver_compliance_items/
driver_vehicle_history, never bypasses get_dispatch_eligibility's own
decision/blocking_reasons contract, and every edit of an existing
driver_assignments row requires its caller-supplied expected_version -
except for a same-state duplicate call (plan Sec2.4a: "no error, no
state change" for a double-submitted accept/decline/etc.), which is
idempotent-safe precisely because it writes nothing and so has nothing
for a version check to protect."""

from sqlalchemy import text
from sqlalchemy.engine import Connection

import db_client
from application.assignments import flags
from application.assignments.models import AssignmentTransitionResult, CreateAssignmentResult
from application.auth.models import AuthenticatedActor
from application.auth.permissions import Permission, require_permission
from application.compliance.persistence import resolve_app_user_id
from application.compliance.queries import get_dispatch_eligibility
from application.exceptions import CommandFailedError, ConflictError, NotFoundError, ValidationError

_OUTSTANDING_STATUSES = ("Proposed", "Accepted")


def _assert_not_in_maintenance() -> None:
    flags.assert_owner_operator_writable()


def log_assignment_rejection(
    *,
    enrollment_id: int,
    attempted_load_id: int,
    attempted_starts_at: str,
    attempted_ends_at: str,
    reason: str,
    actor: AuthenticatedActor,
    conflicting_assignment_id: int | None = None,
) -> None:
    """Always opens its OWN fresh transaction/connection, never accepts a
    caller's `conn` - this is the whole point (plan Sec2.4): the business
    write this records failed and its transaction is rolling back (or has
    already rolled back) via a connection this function must never share,
    so the audit row survives regardless of that outcome. Deliberately
    separate from the domain_events/outbox pipeline (REALTIME_EVENTS.md's
    "same transaction as the business write" contract is exactly the
    guarantee this record must NOT depend on)."""
    with db_client.transaction() as log_conn:
        actor_id = resolve_app_user_id(log_conn, actor)
        log_conn.execute(
            text(
                """
                insert into assignment_rejection_log
                    (enrollment_id, attempted_load_id, attempted_starts_at, attempted_ends_at,
                     conflicting_assignment_id, reason, actor_id)
                values
                    (:enrollment_id, :attempted_load_id, :attempted_starts_at, :attempted_ends_at,
                     :conflicting_assignment_id, :reason, :actor_id)
                """
            ),
            {
                "enrollment_id": enrollment_id, "attempted_load_id": attempted_load_id,
                "attempted_starts_at": attempted_starts_at, "attempted_ends_at": attempted_ends_at,
                "conflicting_assignment_id": conflicting_assignment_id, "reason": reason, "actor_id": actor_id,
            },
        )


def create_assignment(
    *,
    actor: AuthenticatedActor,
    driver_id: int,
    load_id: int,
    planned_starts_at: str,
    planned_ends_at: str,
    appointment_at: str | None = None,
    conn: Connection | None = None,
) -> CreateAssignmentResult:
    """Proposes a driver for a load over an explicit planned window - no
    default window, ever (plan Sec2.11, finding #8: an all-day default
    would break CaliTrans' confirmed multiple-moves-per-day workflow).
    Resolves driver_id -> the driver's current Active enrollment, locked
    FOR UPDATE (resource 1) before the eligibility read (resources 2/3)
    and the insert (resource 4) - see this module's docstring for the
    full lock order and why conn threads through to apply_transition."""
    require_permission(actor, Permission.DISPATCH_TRANSITION)
    _assert_not_in_maintenance()

    if not planned_starts_at or not planned_ends_at:
        raise ValidationError("planned_starts_at and planned_ends_at are both required - no default window.")

    if conn is None:
        with db_client.transaction() as new_conn:
            return create_assignment(
                actor=actor, driver_id=driver_id, load_id=load_id,
                planned_starts_at=planned_starts_at, planned_ends_at=planned_ends_at,
                appointment_at=appointment_at, conn=new_conn,
            )

    # The load is the first lock in the global ordering, including for the
    # standalone command. Integrated callers already hold this same lock.
    load = conn.execute(text("select status from loads where id=:id for no key update"), {"id": load_id}).first()
    if load is None:
        raise NotFoundError(f"Load {load_id} not found.")
    if load.status in ("Completed", "Cancelled"):
        raise ValidationError("Cannot propose an assignment for a completed or cancelled load.")

    enrollment = conn.execute(
        text("select id, driver_id from driver_enrollments where driver_id = :driver_id and status = 'Active' for no key update"),
        {"driver_id": driver_id},
    ).first()
    if enrollment is None:
        raise NotFoundError(f"Driver {driver_id} has no active enrollment.")

    identity = conn.execute(text("""
        select d.driver_name, v.truck_number from drivers d
        join driver_vehicle_history v on v.enrollment_id=:enrollment_id
        where d.id=:driver_id and v.ended_at is null and not v.ended_at_unknown
    """), {"driver_id": driver_id, "enrollment_id": enrollment.id}).first()
    if identity is None or not identity.driver_name or not identity.truck_number:
        raise ValidationError("Driver must have an active enrollment and current truck.")

    if flags.owner_operator_eligibility_enforced():
        eligibility = get_dispatch_eligibility(driver_id, conn=conn)
        if not eligibility.eligible:
            raise ValidationError(
                f"Driver {driver_id} is not eligible for dispatch ({eligibility.decision}): "
                f"{[r.code for r in eligibility.blocking_reasons]}."
            )

    try:
        row = conn.execute(
            text(
                """
                insert into driver_assignments (enrollment_id, load_id, planned_starts_at, planned_ends_at, appointment_at)
                values (:enrollment_id, :load_id, :planned_starts_at, :planned_ends_at, :appointment_at)
                returning id, status, version
                """
            ),
            {
                "enrollment_id": enrollment.id, "load_id": load_id,
                "planned_starts_at": planned_starts_at, "planned_ends_at": planned_ends_at,
                "appointment_at": appointment_at,
            },
        ).one()
    except Exception as exc:  # noqa: BLE001
        message = str(exc)
        if "driver_assignments_valid_window" in message:
            raise ValidationError("planned_ends_at must be after planned_starts_at.") from exc
        if "driver_assignments_no_overlap" in message or "uq_driver_assignments_one_outstanding_per_load" in message:
            reason = (
                "Overlapping assignment window for this driver."
                if "driver_assignments_no_overlap" in message
                else f"Load {load_id} already has an outstanding assignment."
            )
            log_assignment_rejection(
                enrollment_id=enrollment.id, attempted_load_id=load_id,
                attempted_starts_at=planned_starts_at, attempted_ends_at=planned_ends_at,
                reason=reason, actor=actor,
            )
            raise ConflictError(reason, reason=(
                "assignment_overlap" if "driver_assignments_no_overlap" in message else "assignment_outstanding"
            )) from exc
        raise

    _emit_assignment_status_changed(conn, assignment_id=row.id, load_id=load_id,
                                    enrollment_id=enrollment.id, status=row.status)

    from services.dispatch_transition_service import _update_load, _emit_load_assignment_changed_event
    updates = {"Driver Name": identity.driver_name.strip(), "Truck Assigned": identity.truck_number.strip()}
    _update_load(load_id, updates, conn=conn, actor_display_name=actor.actor)
    _emit_load_assignment_changed_event(load_id, updates, conn=conn, actor=actor.actor)

    return CreateAssignmentResult(assignment_id=row.id, enrollment_id=enrollment.id, status=row.status, version=row.version)


def accept_assignment(
    *, actor: AuthenticatedActor, assignment_id: int, expected_version: int, conn: Connection | None = None
) -> AssignmentTransitionResult:
    """Owner decision 7 (plan Sec2.3a): re-runs eligibility here too, not
    only at proposal - a driver eligible when proposed may have become
    ineligible by the time acceptance is recorded. Re-acquires resources
    1-3 (enrollment lock + eligibility read) before resource 4's row
    lock, same order create_assignment uses."""
    require_permission(actor, Permission.DISPATCH_TRANSITION)
    _assert_not_in_maintenance()

    if conn is None:
        with db_client.transaction() as new_conn:
            return accept_assignment(actor=actor, assignment_id=assignment_id, expected_version=expected_version, conn=new_conn)

    peek = conn.execute(text("select enrollment_id, load_id, status from driver_assignments where id = :id"), {"id": assignment_id}).first()
    if peek is None:
        raise NotFoundError(f"Assignment {assignment_id} not found.")
    if peek.status not in ("Proposed", "Accepted"):
        raise ValidationError(f"Cannot accept an assignment in status {peek.status!r}.")

    load = conn.execute(text("select driver_name, truck_assigned from loads where id=:id for no key update"),
                        {"id": peek.load_id}).first()

    if peek.status == "Accepted":
        row = conn.execute(text("select status, version from driver_assignments where id=:id for update"),
                           {"id": assignment_id}).one()
        if row.status == "Accepted":
            return AssignmentTransitionResult(assignment_id=assignment_id, status="Accepted", version=row.version, changed=False)
        raise ValidationError(f"Cannot accept an assignment in status {row.status!r}.")

    enrollment = conn.execute(
        text("select driver_id from driver_enrollments where id = :id for update"), {"id": peek.enrollment_id}
    ).first()
    if enrollment is None:
        raise NotFoundError(f"Enrollment {peek.enrollment_id} not found.")

    identity = conn.execute(text("""
        select d.driver_name, v.truck_number from drivers d
        join driver_vehicle_history v on v.enrollment_id=:enrollment_id
        where d.id=:driver_id and v.ended_at is null and not v.ended_at_unknown
    """), {"driver_id": enrollment.driver_id, "enrollment_id": peek.enrollment_id}).first()
    if (load is None or identity is None or (load.driver_name or '').strip() != (identity.driver_name or '').strip()
            or (load.truck_assigned or '').strip() != (identity.truck_number or '').strip()):
        raise ValidationError("Load assignment does not match the driver's current vehicle.")

    if flags.owner_operator_eligibility_enforced():
        eligibility = get_dispatch_eligibility(enrollment.driver_id, conn=conn)
        if not eligibility.eligible:
            raise ValidationError(
                f"Driver is no longer eligible for dispatch ({eligibility.decision}): "
                f"{[r.code for r in eligibility.blocking_reasons]}."
            )

    row = conn.execute(
        text("select status, version from driver_assignments where id = :id for update"), {"id": assignment_id}
    ).first()
    if row.status == "Accepted":
        return AssignmentTransitionResult(assignment_id=assignment_id, status="Accepted", version=row.version, changed=False)
    if row.status != "Proposed":
        raise ValidationError(f"Cannot accept an assignment in status {row.status!r}.")
    if row.version != expected_version:
        raise ConflictError("This assignment was changed by someone else. Refresh and try again.")

    new_version = conn.execute(
        text(
            "update driver_assignments set status = 'Accepted', version = version + 1, responded_at = now() "
            "where id = :id returning version"
        ),
        {"id": assignment_id},
    ).scalar_one()
    _emit_assignment_status_changed(conn, assignment_id=assignment_id, load_id=None, enrollment_id=peek.enrollment_id, status="Accepted")
    return AssignmentTransitionResult(assignment_id=assignment_id, status="Accepted", version=new_version, changed=True)


def _simple_transition(
    *, actor: AuthenticatedActor, assignment_id: int, expected_version: int,
    allowed_from: tuple[str, ...], to_status: str, extra_set_sql: str = "", extra_params: dict | None = None,
) -> AssignmentTransitionResult:
    """Lock the load before the assignment and update its projection atomically."""
    require_permission(actor, Permission.DISPATCH_TRANSITION)
    _assert_not_in_maintenance()

    with db_client.transaction() as conn:
        peek = conn.execute(text("select load_id from driver_assignments where id = :id"), {"id": assignment_id}).first()
        if peek is None:
            raise NotFoundError(f"Assignment {assignment_id} not found.")
        conn.execute(text("select id from loads where id=:id for update"), {"id": peek.load_id})
        row = conn.execute(
            text("select enrollment_id, status, version from driver_assignments where id = :id for update"),
            {"id": assignment_id},
        ).first()
        if row is None:
            raise NotFoundError(f"Assignment {assignment_id} not found.")
        if row.status == to_status:
            return AssignmentTransitionResult(assignment_id=assignment_id, status=to_status, version=row.version, changed=False)
        if row.status not in allowed_from:
            raise ValidationError(f"Cannot move an assignment from {row.status!r} to {to_status!r}.")
        if row.version != expected_version:
            raise ConflictError("This assignment was changed by someone else. Refresh and try again.")

        params = {"id": assignment_id, **(extra_params or {})}
        new_version = conn.execute(
            text(
                f"update driver_assignments set status = :status, version = version + 1, "
                f"responded_at = now() {extra_set_sql} where id = :id returning version"
            ),
            {**params, "status": to_status},
        ).scalar_one()
        if to_status in ("Declined", "Cancelled"):
            from services.dispatch_transition_service import _update_load, _emit_load_assignment_changed_event
            updates = {"Driver Name": "", "Truck Assigned": ""}
            _update_load(peek.load_id, updates, conn=conn, actor_display_name=actor.actor)
            _emit_load_assignment_changed_event(peek.load_id, updates, conn=conn, actor=actor.actor)
        _emit_assignment_status_changed(conn, assignment_id=assignment_id, load_id=None, enrollment_id=row.enrollment_id, status=to_status)

    return AssignmentTransitionResult(assignment_id=assignment_id, status=to_status, version=new_version, changed=True)


def decline_assignment(*, actor: AuthenticatedActor, assignment_id: int, expected_version: int, decline_reason: str) -> AssignmentTransitionResult:
    if not decline_reason or not decline_reason.strip():
        raise ValidationError("decline_reason is required.")
    return _simple_transition(
        actor=actor, assignment_id=assignment_id, expected_version=expected_version,
        allowed_from=("Proposed",), to_status="Declined",
        extra_set_sql=", decline_reason = :decline_reason", extra_params={"decline_reason": decline_reason.strip()},
    )


def cancel_assignment(*, actor: AuthenticatedActor, assignment_id: int, expected_version: int) -> AssignmentTransitionResult:
    return _simple_transition(
        actor=actor, assignment_id=assignment_id, expected_version=expected_version,
        allowed_from=("Proposed", "Accepted"), to_status="Cancelled",
    )


def release_assignment(*, actor: AuthenticatedActor, assignment_id: int, expected_version: int) -> AssignmentTransitionResult:
    return _simple_transition(
        actor=actor, assignment_id=assignment_id, expected_version=expected_version,
        allowed_from=("Completed",), to_status="Released",
    )


def complete_assignment_for_load(*, conn: Connection, load_id: int, actor_display_name: str) -> int | None:
    """System-driven only (plan Sec2.4a) - called by
    services/dispatch_transition_service.py::apply_transition inside its
    own transaction when a load reaches a completion status, never
    exposed as its own API endpoint. Only completes an Accepted
    assignment; a still-Proposed assignment reaching this point is a
    data-integrity anomaly apply_transition logs instead of silently
    forcing - see apply_transition's own integration point. Returns the
    completed assignment's id, or None if there was nothing to complete
    (no outstanding/accepted assignment for this load)."""
    _assert_not_in_maintenance()
    row = conn.execute(
        text(
            "select id, enrollment_id, status from driver_assignments "
            "where load_id = :load_id and status in ('Proposed','Accepted') for update"
        ),
        {"load_id": load_id},
    ).first()
    if row is None:
        return None
    if row.status != "Accepted":
        import logging

        logging.getLogger(__name__).warning(
            "Load %s reached a completion status while its driver_assignments row %s is still %r "
            "(never Accepted) - data-integrity anomaly, not auto-completed.",
            load_id, row.id, row.status,
        )
        return row.id

    conn.execute(
        text("update driver_assignments set status = 'Completed', version = version + 1, actual_end_at = now() where id = :id"),
        {"id": row.id},
    )
    _emit_assignment_status_changed(conn, assignment_id=row.id, load_id=load_id, enrollment_id=row.enrollment_id, status="Completed")
    return row.id


def _emit_assignment_status_changed(conn: Connection, *, assignment_id: int, load_id: int | None, enrollment_id: int, status: str) -> None:
    """Plan Sec2.10 - minimal invalidation-only event, no sensitive
    payload. load_id is looked up when not already known to the caller
    (the lifecycle-transition commands only have assignment_id/
    enrollment_id in scope at the point of writing)."""
    from realtime.events import publish_event, time_bucketed_key

    resolved_load_id = load_id
    if resolved_load_id is None:
        resolved_load_id = conn.execute(
            text("select load_id from driver_assignments where id = :id"), {"id": assignment_id}
        ).scalar_one()

    publish_event(
        conn=conn,
        event_type="assignment.status_changed",
        aggregate_type="driver_assignment",
        aggregate_id=str(assignment_id),
        idempotency_key=time_bucketed_key("assignment.status_changed", str(assignment_id), status),
        version=None,
        actor=None,
        metadata={"assignment_id": assignment_id, "load_id": resolved_load_id, "enrollment_id": enrollment_id, "status": status},
    )
