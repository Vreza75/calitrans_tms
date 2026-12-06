from __future__ import annotations

"""Phase 10D-2 enrollment lifecycle commands. DRIVER_ENROLLMENT_MANAGE
(manager/admin only) for create/end/replace-truck; DRIVER_OPERATIONAL_EDIT
(dispatcher+) for the availability toggle only.

Codex findings #1/#2: create_enrollment (new or re-enrollment) never
accepts an explicit driver_number - always nextval('driver_number_seq').
Explicit historical numbering is reserved for the backfill script only.

Codex finding #3: every expected_version/expected_*_unknown-adjacent
concurrency token here is a required parameter, not optional.

Codex finding #4: replace_truck increments driver_enrollments.version
atomically (in the same transaction as the vehicle-history swap) and
returns the new version, so a caller's next write has the correct token
without a separate read.

Codex finding #5: end_enrollment/set_driver_availability/replace_truck
each keep drivers.status/drivers.truck_number (the legacy roster
projection GET /drivers/active still reads) synchronized in the same
transaction as the authoritative write.

Known, deliberate gap (unchanged from the prior pass, still documented):
end_enrollment does not check for outstanding assignments -
driver_assignments does not exist until Phase 10D-4."""

from sqlalchemy import text

import db_client
from application.auth.models import AuthenticatedActor
from application.assignments.flags import assert_owner_operator_writable
from application.assignments.events import emit_change
from application.auth.permissions import Permission, require_permission
from application.enrollments.models import CreateEnrollmentResult, ReplaceTruckResult
from application.exceptions import ConflictError, NotFoundError, ValidationError
from application.enrollments.persistence import lock_driver_number_allocation, sync_roster_projection

_AVAILABILITY_VALUES = {"Active", "Inactive"}


def create_enrollment(
    *,
    actor: AuthenticatedActor,
    driver_id: int,
    started_at: str | None = None,
    started_at_unknown: bool = False,
) -> CreateEnrollmentResult:
    """New or re-enrollment - the DB's one-active-enrollment partial
    unique index is the authoritative guard. Re-activates the legacy
    drivers.status to 'Active' (Codex finding #5) - a returning driver's
    roster row must stop reading as Historical/Inactive the moment a new
    enrollment actually exists."""
    require_permission(actor, Permission.DRIVER_ENROLLMENT_MANAGE)
    assert_owner_operator_writable()

    if started_at is None and not started_at_unknown:
        raise ValidationError("started_at is required unless started_at_unknown is True.")

    with db_client.transaction() as conn:
        lock_driver_number_allocation(conn)
        exists = conn.execute(text("select 1 from drivers where id = :id"), {"id": driver_id}).first()
        if exists is None:
            raise NotFoundError(f"Driver {driver_id} not found.")

        try:
            enrollment_id, assigned_number = conn.execute(
                text(
                    """
                    insert into driver_enrollments
                        (driver_id, driver_number, started_at, started_at_unknown)
                    values
                        (:driver_id, nextval('driver_number_seq'), :started_at, :started_at_unknown)
                    returning id, driver_number
                    """
                ),
                {
                    "driver_id": driver_id,
                    "started_at": started_at,
                    "started_at_unknown": started_at_unknown,
                },
            ).one()
        except Exception as exc:  # noqa: BLE001
            if "uq_driver_enrollments_one_active" in str(exc):
                raise ConflictError(f"Driver {driver_id} already has an active enrollment.") from exc
            raise

        sync_roster_projection(conn, driver_id)
        emit_change(conn, "enrollment.status_changed", "driver_enrollment", enrollment_id,
                    enrollment_id=enrollment_id, driver_id=driver_id, status="Active")
        emit_change(conn, "driver.eligibility_changed", "driver", driver_id, driver_id=driver_id)

    return CreateEnrollmentResult(enrollment_id=enrollment_id, driver_number=assigned_number)


def end_enrollment(
    *,
    actor: AuthenticatedActor,
    enrollment_id: int,
    expected_version: int,
    ended_at: str | None = None,
    ended_at_unknown: bool = False,
) -> None:
    """Ends the enrollment AND its current vehicle-history row (if any)
    in the same transaction, and sets the legacy drivers.status to
    'Historical' (Codex finding #5).

    Phase 10D-4 addition (plan Sec2.4/Sec11.9): blocked while the
    enrollment has any driver_assignments row in Proposed/Accepted -
    the blocking load ids are listed in the error so a manager/admin
    knows exactly what to resolve (decline/cancel/complete each) before
    retrying. Checked under this same enrollment row lock (resource 1),
    so a concurrent create_assignment either wins the race and leaves a
    row this check then sees, or loses it to this termination - see
    application/assignments/commands.py's module docstring for the
    shared lock order both sides respect."""
    require_permission(actor, Permission.DRIVER_ENROLLMENT_MANAGE)
    assert_owner_operator_writable()

    if ended_at is None and not ended_at_unknown:
        raise ValidationError("ended_at is required unless ended_at_unknown is True.")

    with db_client.transaction() as conn:
        row = conn.execute(
            text("select driver_id, version, status from driver_enrollments where id = :id for update"),
            {"id": enrollment_id},
        ).first()
        if row is None:
            raise NotFoundError(f"Enrollment {enrollment_id} not found.")
        if row.version != expected_version:
            raise ConflictError("This enrollment was changed by someone else. Refresh and try again.")
        if row.status == "Ended":
            raise ValidationError(f"Enrollment {enrollment_id} is already Ended.")

        blocking_loads = conn.execute(
            text(
                "select load_id from driver_assignments "
                "where enrollment_id = :id and status in ('Proposed','Accepted') order by load_id"
            ),
            {"id": enrollment_id},
        ).fetchall()
        if blocking_loads:
            load_ids = [r.load_id for r in blocking_loads]
            raise ValidationError(
                f"Cannot end enrollment {enrollment_id}: outstanding assignment(s) for load(s) {load_ids}. "
                "Resolve (decline, cancel, or complete) every outstanding assignment first."
            )

        conn.execute(
            text(
                """
                update driver_enrollments
                set status = 'Ended', ended_at = :ended_at, ended_at_unknown = :ended_at_unknown,
                    version = version + 1
                where id = :id
                """
            ),
            {"id": enrollment_id, "ended_at": ended_at, "ended_at_unknown": ended_at_unknown},
        )

        conn.execute(
            text(
                """
                update driver_vehicle_history
                set ended_at = :ended_at, ended_at_unknown = :ended_at_unknown
                where enrollment_id = :id and ended_at is null and not ended_at_unknown
                """
            ),
            {"id": enrollment_id, "ended_at": ended_at, "ended_at_unknown": ended_at_unknown},
        )

        sync_roster_projection(conn, row.driver_id)
        emit_change(conn, "enrollment.status_changed", "driver_enrollment", enrollment_id,
                    enrollment_id=enrollment_id, driver_id=row.driver_id, status="Ended")
        emit_change(conn, "driver.eligibility_changed", "driver", row.driver_id, driver_id=row.driver_id)


def set_driver_availability(
    *, actor: AuthenticatedActor, enrollment_id: int, expected_version: int, availability: str
) -> None:
    """Day-to-day Active/Inactive toggle - mirrors onto legacy
    drivers.status (Codex finding #5), since that is still the column
    GET /drivers/active filters on."""
    require_permission(actor, Permission.DRIVER_OPERATIONAL_EDIT)
    assert_owner_operator_writable()

    if availability not in _AVAILABILITY_VALUES:
        raise ValidationError(f"availability must be one of {sorted(_AVAILABILITY_VALUES)}.")

    with db_client.transaction() as conn:
        row = conn.execute(
            text("select driver_id, version, status from driver_enrollments where id = :id for update"),
            {"id": enrollment_id},
        ).first()
        if row is None:
            raise NotFoundError(f"Enrollment {enrollment_id} not found.")
        if row.version != expected_version:
            raise ConflictError("This enrollment was changed by someone else. Refresh and try again.")
        if row.status != "Active":
            raise ValidationError("Cannot change availability on an Ended enrollment.")

        conn.execute(
            text("update driver_enrollments set availability = :availability, version = version + 1 where id = :id"),
            {"id": enrollment_id, "availability": availability},
        )
        sync_roster_projection(conn, row.driver_id)
        emit_change(conn, "driver.availability_changed", "driver", row.driver_id,
                    driver_id=row.driver_id, status=availability)
        emit_change(conn, "driver.eligibility_changed", "driver", row.driver_id, driver_id=row.driver_id)


def replace_truck(
    *,
    actor: AuthenticatedActor,
    enrollment_id: int,
    expected_enrollment_version: int,
    truck_number: str | None = None,
    vin: str | None = None,
    license_plate: str | None = None,
    truck_year: int | None = None,
    truck_make: str | None = None,
    truck_weight: float | None = None,
    truck_value: float | None = None,
    registration_number: str | None = None,
    registration_expires_on: str | None = None,
    last_inspection_on: str | None = None,
    inspection_result: str | None = None,
) -> ReplaceTruckResult:
    """Ends the current vehicle-history row (if one exists) and starts a
    new one, suitability_status always 'Pending Verification'. Codex
    finding #4: increments driver_enrollments.version atomically and
    returns it. Codex finding #5: mirrors truck_number onto legacy
    drivers.truck_number in the same transaction."""
    require_permission(actor, Permission.DRIVER_ENROLLMENT_MANAGE)
    assert_owner_operator_writable()

    with db_client.transaction() as conn:
        enrollment = conn.execute(
            text("select driver_id, version, status from driver_enrollments where id = :id for update"),
            {"id": enrollment_id},
        ).first()
        if enrollment is None:
            raise NotFoundError(f"Enrollment {enrollment_id} not found.")
        if enrollment.version != expected_enrollment_version:
            raise ConflictError("This enrollment was changed by someone else. Refresh and try again.")
        if enrollment.status != "Active":
            raise ValidationError("Cannot assign a vehicle to an Ended enrollment.")

        ended_id = conn.execute(
            text(
                """
                update driver_vehicle_history
                set ended_at = now(), ended_at_unknown = false
                where enrollment_id = :id and ended_at is null and not ended_at_unknown
                returning id
                """
            ),
            {"id": enrollment_id},
        ).scalar_one_or_none()

        new_id = conn.execute(
            text(
                """
                insert into driver_vehicle_history
                    (enrollment_id, truck_number, vin, license_plate, truck_year, truck_make,
                     truck_weight, truck_value, registration_number, registration_expires_on,
                     last_inspection_on, inspection_result)
                values
                    (:enrollment_id, :truck_number, :vin, :license_plate, :truck_year, :truck_make,
                     :truck_weight, :truck_value, :registration_number, :registration_expires_on,
                     :last_inspection_on, :inspection_result)
                returning id
                """
            ),
            {
                "enrollment_id": enrollment_id, "truck_number": truck_number, "vin": vin,
                "license_plate": license_plate, "truck_year": truck_year, "truck_make": truck_make,
                "truck_weight": truck_weight, "truck_value": truck_value,
                "registration_number": registration_number,
                "registration_expires_on": registration_expires_on,
                "last_inspection_on": last_inspection_on, "inspection_result": inspection_result,
            },
        ).scalar_one()

        new_version = conn.execute(
            text("update driver_enrollments set version = version + 1 where id = :id returning version"),
            {"id": enrollment_id},
        ).scalar_one()

        sync_roster_projection(conn, enrollment.driver_id)
        emit_change(conn, "driver.eligibility_changed", "driver", enrollment.driver_id, driver_id=enrollment.driver_id)

    return ReplaceTruckResult(
        new_vehicle_history_id=new_id, ended_vehicle_history_id=ended_id, new_enrollment_version=new_version
    )
