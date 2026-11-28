from __future__ import annotations

"""Canonical driver (person) record commands - Phase 10D-2. Supersedes
application/admin/commands.py::create_driver once admin_pages.py is
repointed here (not done in this pass - see Task 3 of
docs/architecture/PHASE_10D_DRIVER_EQUIPMENT_PLAN.md). create_driver is
atomic with the driver's first enrollment (and optional initial vehicle
record) in one transaction - a driver row can never exist with no
enrollment at all, closing the gap the required safeguard "atomic
driver/enrollment creation" names.

Two separate update commands, not one with **fields, per the approved
write-allowlist design: update_driver_profile (MASTER_DATA_EDIT,
manager/admin) covers the full record; update_driver_contact
(DRIVER_OPERATIONAL_EDIT, dispatcher+) covers only phone/email. Neither
function has a parameter for motive_password - it cannot be written
through this module under any circumstance."""

from sqlalchemy import text

import db_client
from application.auth.models import AuthenticatedActor
from application.auth.permissions import Permission, require_permission
from application.drivers.models import CreateDriverResult
from application.exceptions import ConflictError, NotFoundError, ValidationError


def create_driver(
    *,
    actor: AuthenticatedActor,
    driver_name: str,
    phone: str = "",
    email: str = "",
    carrier_id: int | None = None,
    driver_number: int | None = None,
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
        driver_id = conn.execute(
            text(
                "insert into drivers (driver_name, phone, email, carrier_id) "
                "values (:driver_name, :phone, :email, :carrier_id) returning id"
            ),
            {
                "driver_name": driver_name,
                "phone": phone.strip() or None,
                "email": email.strip() or None,
                "carrier_id": carrier_id,
            },
        ).scalar_one()

        try:
            enrollment_id = conn.execute(
                text(
                    """
                    insert into driver_enrollments
                        (driver_id, driver_number, started_at, started_at_unknown)
                    values
                        (:driver_id, coalesce(:driver_number, nextval('driver_number_seq')),
                         :started_at, :started_at_unknown)
                    returning id, driver_number
                    """
                ),
                {
                    "driver_id": driver_id,
                    "driver_number": driver_number,
                    "started_at": enrollment_started_at,
                    "started_at_unknown": enrollment_started_at_unknown,
                },
            ).one()
        except Exception as exc:  # noqa: BLE001 - translated to a clean application error
            if "driver_enrollments_driver_number_key" in str(exc):
                raise ConflictError(f"Driver number {driver_number} is already in use.") from exc
            raise

        enrollment_id, assigned_number = enrollment_id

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
    expected_updated_at: str | None = None,
    driver_name: str | None = None,
    driver_license: str | None = None,
    dob: str | None = None,
    dashcam_number: str | None = None,
    connector_type: str | None = None,
    motive_id: str | None = None,
    carrier_id: int | None = None,
) -> None:
    """Full-profile edit - manager/admin only. Explicit allowlist: these
    are the only columns this function can write; status/truck/enrollment
    fields are not parameters here at all (they live on driver_enrollments/
    driver_vehicle_history, gated by DRIVER_ENROLLMENT_MANAGE instead)."""
    require_permission(actor, Permission.MASTER_DATA_EDIT)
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
    expected_updated_at: str | None = None,
    phone: str | None = None,
    email: str | None = None,
) -> None:
    """Contact-only edit - dispatcher-reachable (approved capability
    expansion, docs/architecture/BUSINESS_REQUIREMENTS.md Sec12.6)."""
    require_permission(actor, Permission.DRIVER_OPERATIONAL_EDIT)
    _update_driver_columns(
        driver_id=driver_id,
        expected_updated_at=expected_updated_at,
        fields={
            "phone": phone.strip() if phone is not None else None,
            "email": email.strip() if email is not None else None,
        },
    )


def _update_driver_columns(*, driver_id: int, expected_updated_at: str | None, fields: dict) -> None:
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
        if expected_updated_at is not None and str(row[0]) != str(expected_updated_at):
            raise ConflictError("This driver record was changed by someone else. Refresh and try again.")

        set_clause = ", ".join(f"{col} = :{col}" for col in fields)
        conn.execute(
            text(f"update drivers set {set_clause} where id = :id"),
            {**fields, "id": driver_id},
        )
