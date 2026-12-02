from __future__ import annotations

"""Phase 10D-3 compliance/vehicle-suitability commands. DRIVER_COMPLIANCE_VERIFY
(manager/admin only) for every write in this module - entering/renewing a
compliance record, verifying/rejecting it, flipping a type's mandatory
flag, and verifying a replacement truck's suitability are all facets of
the same "compliance approval" authority the plan's permission matrix
reserves to management, not dispatcher (plan Sec2.7).

Preserves every certified Phase 10D-2 safeguard unmodified: no command
here accepts a driver_number/enrollment/vehicle-identity field, nothing
here writes driver_enrollments or drivers.status/truck_number, and every
edit of an existing row requires its caller-supplied version token - no
default that would let a caller skip the check (Codex findings #1-#5).

Regulatory note (unresolved, carried forward from the plan - see
BUSINESS_REQUIREMENTS.md Sec3.5/Sec4.7): set_item_type_mandatory exists
so the capability the plan's permission matrix describes is not missing,
but flipping is_mandatory_for_dispatch to true is a business/regulatory
decision outside engineering authority, requiring the same CLAUDE.md
#Database Safety disclosure as a migration. Nothing in this module, the
migration's seed data, or this phase's own tests calls it with true for
CDL/TWIC/MEDICAL_CERT - every seeded row stays false until that
disclosure happens separately."""

from sqlalchemy import text

import db_client
from application.auth.models import AuthenticatedActor
from application.assignments.flags import assert_owner_operator_writable
from application.assignments.events import emit_change
from application.auth.permissions import Permission, require_permission
from application.compliance.models import (
    AlertSweepResult,
    UpsertComplianceItemResult,
    VerifyComplianceItemResult,
    VerifySuitabilityResult,
)
from application.compliance.persistence import resolve_app_user_id
from application.exceptions import ConflictError, NotFoundError, ValidationError

_VERIFY_DECISIONS = {"Verified", "Rejected"}
_ALERT_THRESHOLDS_DAYS = (90, 60, 30)


def _select_current_for_update(conn, driver_id: int, item_type: str):
    """Factored out so a concurrency test can monkeypatch this exact
    call site to force two callers' read-then-insert windows to
    genuinely overlap (same pattern as application/enrollments/
    persistence.py::lock_driver_number_allocation's test hook) - when no
    current row exists yet, FOR UPDATE locks nothing (there is no row to
    lock), so the real protection for two concurrent first-ever inserts
    is the uq_driver_compliance_items_one_current index at INSERT time,
    not this SELECT; a test must force both INSERTs to be in-flight at
    once to actually exercise that index, not just call this function
    twice in sequence."""
    return conn.execute(
        text(
            "select id, version from driver_compliance_items "
            "where driver_id = :driver_id and item_type = :item_type and is_current for update"
        ),
        {"driver_id": driver_id, "item_type": item_type},
    ).first()


def upsert_compliance_item(
    *,
    actor: AuthenticatedActor,
    driver_id: int,
    item_type: str,
    expected_current_item_id: int | None,
    expected_current_version: int | None,
    identifier: str | None = None,
    issued_on: str | None = None,
    expires_on: str | None = None,
) -> UpsertComplianceItemResult:
    """New record, or a renewal of an existing one (plan Sec2.3): never
    updates an existing row's expires_on/identifier in place. If a
    current row exists for (driver_id, item_type), it is flipped to
    is_current=false and the new row's supersedes_item_id points at it -
    all in one transaction, after comparing the locked current ID/version
    with the caller's snapshot (or explicitly expected absence). The new row
    starts status='Pending Verification' (RESOLVED-2: never defaults to
    Valid/Verified), even if the prior cycle was already Verified.

    Concurrent first-ever insert for the same (driver_id, item_type):
    there is no existing row to lock, so two concurrent callers can both
    reach the insert; the uq_driver_compliance_items_one_current partial
    unique index lets exactly one commit - the loser's IntegrityError is
    translated to a ConflictError here, not a raw database error."""
    require_permission(actor, Permission.DRIVER_COMPLIANCE_VERIFY)
    assert_owner_operator_writable()

    if (expected_current_item_id is None) != (expected_current_version is None):
        raise ValidationError("Supply both current item ID and version, or null for both.")

    if issued_on is not None and expires_on is not None and str(expires_on) < str(issued_on):
        raise ValidationError("expires_on cannot be before issued_on.")

    with db_client.transaction() as conn:
        exists = conn.execute(text("select 1 from drivers where id = :id"), {"id": driver_id}).first()
        if exists is None:
            raise NotFoundError(f"Driver {driver_id} not found.")

        current = _select_current_for_update(conn, driver_id, item_type)

        actual = (current.id, current.version) if current is not None else (None, None)
        if actual != (expected_current_item_id, expected_current_version):
            raise ConflictError("The current compliance record changed. Discard the draft and start again.")

        supersedes_item_id = current.id if current is not None else None
        if current is not None:
            conn.execute(
                text("update driver_compliance_items set is_current = false, version = version + 1 where id = :id"),
                {"id": current.id},
            )

        try:
            new_id = conn.execute(
                text(
                    """
                    insert into driver_compliance_items
                        (driver_id, item_type, identifier, issued_on, expires_on, supersedes_item_id)
                    values
                        (:driver_id, :item_type, :identifier, :issued_on, :expires_on, :supersedes_item_id)
                    returning id
                    """
                ),
                {
                    "driver_id": driver_id, "item_type": item_type, "identifier": identifier,
                    "issued_on": issued_on, "expires_on": expires_on, "supersedes_item_id": supersedes_item_id,
                },
            ).scalar_one()
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            if "uq_driver_compliance_items_one_current" in message:
                raise ConflictError(
                    f"Driver {driver_id} already has a current {item_type} record (concurrent create)."
                ) from exc
            if "driver_compliance_items_item_type_fkey" in message:
                raise ValidationError(f"Unrecognized item_type {item_type!r}.") from exc
            raise

        emit_change(conn, "driver.eligibility_changed", "driver", driver_id, driver_id=driver_id)
    return UpsertComplianceItemResult(item_id=new_id, supersedes_item_id=supersedes_item_id)


def verify_compliance_item(
    *, actor: AuthenticatedActor, item_id: int, expected_version: int, decision: str
) -> VerifyComplianceItemResult:
    """Transitions a current item's status to Verified or Rejected.
    Cannot verify a superseded (is_current=false) record - only the
    current cycle is ever actionable; a renewal already created a fresh
    Pending Verification row to act on instead."""
    require_permission(actor, Permission.DRIVER_COMPLIANCE_VERIFY)
    assert_owner_operator_writable()

    if decision not in _VERIFY_DECISIONS:
        raise ValidationError(f"decision must be one of {sorted(_VERIFY_DECISIONS)}.")

    with db_client.transaction() as conn:
        row = conn.execute(
            text("select driver_id, version, is_current from driver_compliance_items where id = :id for update"),
            {"id": item_id},
        ).first()
        if row is None:
            raise NotFoundError(f"Compliance item {item_id} not found.")
        if row.version != expected_version:
            raise ConflictError("This compliance item was changed by someone else. Refresh and try again.")
        if not row.is_current:
            raise ValidationError("Cannot verify a superseded compliance record - act on the current cycle instead.")

        resolved_by = resolve_app_user_id(conn, actor)
        new_version = conn.execute(
            text(
                """
                update driver_compliance_items
                set status = :decision, verified_by = :verified_by, verified_at = now(), version = version + 1
                where id = :id
                returning version
                """
            ),
            {"id": item_id, "decision": decision, "verified_by": resolved_by},
        ).scalar_one()

        emit_change(conn, "driver.eligibility_changed", "driver", row.driver_id, driver_id=row.driver_id)
    return VerifyComplianceItemResult(item_id=item_id, new_version=new_version)


def verify_vehicle_suitability(
    *, actor: AuthenticatedActor, vehicle_history_id: int, expected_version: int, decision: str
) -> VerifySuitabilityResult:
    """Verifies or rejects a driver_vehicle_history row's suitability -
    the compliance-approval half of plan Sec2.2's E-05 rule ("a
    replacement truck never inherits eligibility"). Restricted to the
    enrollment's current (not ended) vehicle row: verifying a historical
    record that a concurrent replace_truck has just superseded is
    rejected cleanly rather than silently approving a truck that is no
    longer in use - the same row lock also serializes against
    application/enrollments/commands.py::replace_truck's "end the
    current row" update on the same row, so the two cannot race."""
    require_permission(actor, Permission.DRIVER_COMPLIANCE_VERIFY)
    assert_owner_operator_writable()

    if decision not in _VERIFY_DECISIONS:
        raise ValidationError(f"decision must be one of {sorted(_VERIFY_DECISIONS)}.")

    with db_client.transaction() as conn:
        row = conn.execute(
            text(
                "select enrollment_id, version, ended_at, ended_at_unknown from driver_vehicle_history "
                "where id = :id for update"
            ),
            {"id": vehicle_history_id},
        ).first()
        if row is None:
            raise NotFoundError(f"Vehicle history record {vehicle_history_id} not found.")
        if row.version != expected_version:
            raise ConflictError("This vehicle record was changed by someone else. Refresh and try again.")
        if row.ended_at is not None or row.ended_at_unknown:
            raise ValidationError("Cannot verify suitability of a superseded vehicle record.")

        resolved_by = resolve_app_user_id(conn, actor)
        new_version = conn.execute(
            text(
                """
                update driver_vehicle_history
                set suitability_status = :decision, suitability_verified_by = :verified_by,
                    suitability_verified_at = now(), version = version + 1
                where id = :id
                returning version
                """
            ),
            {"id": vehicle_history_id, "decision": decision, "verified_by": resolved_by},
        ).scalar_one()

        driver_id = conn.execute(text("select driver_id from driver_enrollments where id=:id"), {"id": row.enrollment_id}).scalar_one()
        emit_change(conn, "driver.eligibility_changed", "driver", driver_id, driver_id=driver_id)
    return VerifySuitabilityResult(vehicle_history_id=vehicle_history_id, new_version=new_version)


def set_item_type_mandatory(
    *, actor: AuthenticatedActor, item_type: str, expected_is_mandatory: bool, is_mandatory: bool
) -> None:
    """Flips compliance_item_types.is_mandatory_for_dispatch. See this
    module's docstring - this is a regulatory/business decision, not an
    engineering one; calling this with is_mandatory=True requires its own
    CLAUDE.md #Database Safety-equivalent disclosure, separate from this
    code existing. expected_is_mandatory is this table's concurrency
    token in place of a version column (the table has none - it is a
    tiny, rarely-edited reference table) - a stale read is rejected the
    same as every other edit in this phase, not silently overwritten."""
    require_permission(actor, Permission.DRIVER_COMPLIANCE_VERIFY)
    assert_owner_operator_writable()

    with db_client.transaction() as conn:
        row = conn.execute(
            text("select is_mandatory_for_dispatch from compliance_item_types where item_type = :item_type for update"),
            {"item_type": item_type},
        ).first()
        if row is None:
            raise NotFoundError(f"Unrecognized item_type {item_type!r}.")
        if bool(row.is_mandatory_for_dispatch) != expected_is_mandatory:
            raise ConflictError("This item type's mandatory flag was changed by someone else. Refresh and try again.")

        conn.execute(
            text("update compliance_item_types set is_mandatory_for_dispatch = :value where item_type = :item_type"),
            {"item_type": item_type, "value": is_mandatory},
        )
        emit_change(conn, "driver.eligibility_changed", "driver", "all")


def run_compliance_alert_sweep() -> AlertSweepResult:
    """System-invoked (workers/compliance_handlers.py), not a human
    command - no actor/permission check, same pattern as
    application/inbox/commands.py::request_scheduled_inbox_sync's
    scheduler path. For each of the 90/60/30-day thresholds, inserts one
    driver_compliance_alerts row per current compliance item whose
    expires_on has reached that threshold (idempotent via the table's
    unique(compliance_item_id, threshold_days) constraint - ON CONFLICT
    DO NOTHING, so running this any number of times for the same item/
    threshold pair creates at most one row). A renewal's new item row
    (new id, is_current=true) is independently eligible for all three
    thresholds again, even though the prior cycle already triggered
    them - the uniqueness is keyed on the item's own id, not the
    (driver_id, item_type) pair. Each affected driver gets one empty
    invalidation event in the same transaction."""
    assert_owner_operator_writable()
    created = 0
    affected_drivers: set[int] = set()
    with db_client.transaction() as conn:
        for threshold in _ALERT_THRESHOLDS_DAYS:
            result = conn.execute(
                text(
                    """
                    with inserted as (
                        insert into driver_compliance_alerts (compliance_item_id, threshold_days)
                        select id, :threshold from driver_compliance_items
                        where is_current and expires_on is not null
                          and expires_on <= (current_date + :threshold)
                        on conflict (compliance_item_id, threshold_days) do nothing
                        returning compliance_item_id
                    )
                    select i.driver_id from inserted
                    join driver_compliance_items i on i.id = inserted.compliance_item_id
                    """
                ),
                {"threshold": threshold},
            )
            drivers = result.scalars().all()
            created += len(drivers)
            affected_drivers.update(drivers)
        for driver_id in sorted(affected_drivers):
            emit_change(conn, "driver.compliance_alerts_changed", "driver", driver_id)

    return AlertSweepResult(checked_thresholds=len(_ALERT_THRESHOLDS_DAYS), alerts_created=created)
