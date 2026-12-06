from __future__ import annotations

"""Canonical driver (person) record commands - Phase 10D-2. Supersedes
application/admin/commands.py::create_driver once admin_pages.py is
repointed here (not done in this pass). create_driver is atomic with the
driver's first enrollment (and optional initial vehicle record) in one
transaction - a driver row can never exist with no enrollment at all.

Codex findings #1/#2: normal creation never accepts an explicit
driver_number - every number comes from nextval('driver_number_seq').
Explicit historical numbering is reserved for the controlled backfill
script (scripts/backfill_owner_operator_enrollments.py) only, which does
its own forward-only sequence synchronization - that script's path is
the sole exception, not something this module's public API offers.

Codex finding #3: expected_updated_at is a required parameter on every
mutation here, not an optional one a caller can omit to skip the
concurrency check.

Codex finding #5: drivers.status/drivers.truck_number (the legacy,
still-read-by-GET /drivers/active roster projection) are kept
synchronized, in the same transaction, with whatever the new
driver_enrollments/driver_vehicle_history tables just became
authoritative for - the new tables are authoritative; the legacy
columns are a kept-in-sync projection, not a second source of truth."""

from sqlalchemy import text

import db_client
from application.auth.models import AuthenticatedActor
from application.assignments.flags import assert_owner_operator_writable
from application.assignments.events import emit_change
from application.auth.permissions import Permission, require_permission
from application.drivers.models import CreateDriverResult
from application.exceptions import ConflictError, NotFoundError, ValidationError
from application.enrollments.persistence import lock_driver_number_allocation, sync_roster_projection


def create_driver(
    *,
    actor: AuthenticatedActor,
    driver_name: str,
    phone: str = "",
    email: str = "",
    carrier_id: int | None = None,
    enrollment_started_at: str | None = None,
    enrollment_started_at_unknown: bool = False,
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
) -> CreateDriverResult:
    require_permission(actor, Permission.MASTER_DATA_EDIT)
    assert_owner_operator_writable()

    driver_name = driver_name.strip()
    if not driver_name:
        raise ValidationError("Driver Name is required.")
    if enrollment_started_at is None and not enrollment_started_at_unknown:
        raise ValidationError(
            "enrollment_started_at is required unless enrollment_started_at_unknown is True "
            "(never invent a start date)."
        )

    has_vehicle_fields = any(
        v is not None
        for v in (
            truck_number, vin, license_plate, truck_year, truck_make,
            truck_weight, truck_value, registration_number,
            registration_expires_on, last_inspection_on, inspection_result,
        )
    )

    with db_client.transaction() as conn:
        lock_driver_number_allocation(conn)
        driver_id = conn.execute(
            text(
                "insert into drivers (driver_name, phone, email, carrier_id, truck_number) "
                "values (:driver_name, :phone, :email, :carrier_id, :truck_number) returning id"
            ),
            {
                "driver_name": driver_name,
                "phone": phone.strip() or None,
                "email": email.strip() or None,
                "carrier_id": carrier_id,
                "truck_number": truck_number,
            },
        ).scalar_one()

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
                "started_at": enrollment_started_at,
                "started_at_unknown": enrollment_started_at_unknown,
            },
        ).one()

        vehicle_history_id = None
        if has_vehicle_fields:
            vehicle_history_id = conn.execute(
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
                    "enrollment_id": enrollment_id,
                    "truck_number": truck_number,
                    "vin": vin,
                    "license_plate": license_plate,
                    "truck_year": truck_year,
                    "truck_make": truck_make,
                    "truck_weight": truck_weight,
                    "truck_value": truck_value,
                    "registration_number": registration_number,
                    "registration_expires_on": registration_expires_on,
                    "last_inspection_on": last_inspection_on,
                    "inspection_result": inspection_result,
                },
            ).scalar_one()

        sync_roster_projection(conn, driver_id)
        emit_change(conn, "enrollment.status_changed", "driver_enrollment", enrollment_id,
                    enrollment_id=enrollment_id, driver_id=driver_id, status="Active")
        emit_change(conn, "driver.eligibility_changed", "driver", driver_id, driver_id=driver_id)

    return CreateDriverResult(
        driver_id=driver_id,
        enrollment_id=enrollment_id,
        driver_number=assigned_number,
        vehicle_history_id=vehicle_history_id,
    )


def update_driver_profile(
    *,
    actor: AuthenticatedActor,
    driver_id: int,
    expected_updated_at: str,
    driver_name: str | None = None,
    driver_license: str | None = None,
    dob: str | None = None,
    dashcam_number: str | None = None,
    connector_type: str | None = None,
    motive_id: str | None = None,
    carrier_id: int | None = None,
) -> None:
    """Full-profile edit - manager/admin only. Explicit allowlist: these
    are the only columns this function can write."""
    require_permission(actor, Permission.MASTER_DATA_EDIT)
    assert_owner_operator_writable()
    _update_driver_columns(
        driver_id=driver_id,
        expected_updated_at=expected_updated_at,
        fields={
            "driver_name": driver_name.strip() if driver_name is not None else None,
            "driver_license": driver_license,
            "dob": dob,
            "dashcam_number": dashcam_number,
            "connector_type": connector_type,
            "motive_id": motive_id,
            "carrier_id": carrier_id,
        },
    )


def update_driver_contact(
    *,
    actor: AuthenticatedActor,
    driver_id: int,
    expected_updated_at: str,
    phone: str | None = None,
    email: str | None = None,
) -> None:
    """Contact-only edit - dispatcher-reachable."""
    require_permission(actor, Permission.DRIVER_OPERATIONAL_EDIT)
    assert_owner_operator_writable()
    _update_driver_columns(
        driver_id=driver_id,
        expected_updated_at=expected_updated_at,
        fields={
            "phone": phone.strip() if phone is not None else None,
            "email": email.strip() if email is not None else None,
        },
    )


def _update_driver_columns(*, driver_id: int, expected_updated_at: str, fields: dict) -> None:
    fields = {k: v for k, v in fields.items() if v is not None}
    if not fields:
        return

    with db_client.transaction() as conn:
        row = conn.execute(
            text("select updated_at from drivers where id = :id for update"),
            {"id": driver_id},
        ).first()
        if row is None:
            raise NotFoundError(f"Driver {driver_id} not found.")
        if str(row[0]) != str(expected_updated_at):
            raise ConflictError("This driver record was changed by someone else. Refresh and try again.")

        set_clause = ", ".join(f"{col} = :{col}" for col in fields)
        conn.execute(
            text(f"update drivers set {set_clause} where id = :id"),
            {**fields, "id": driver_id},
        )
