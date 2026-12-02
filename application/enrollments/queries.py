from __future__ import annotations

from sqlalchemy import text

import db_client
from application.enrollments.models import EnrollmentRecord, VehicleRecord

_ENROLLMENT_COLUMNS = (
    "id, driver_id, driver_number, started_at, started_at_unknown, "
    "ended_at, ended_at_unknown, status, availability, version"
)
_VEHICLE_COLUMNS = (
    "id, enrollment_id, truck_number, vin, license_plate, truck_year, truck_make, "
    "truck_weight, truck_value, registration_number, registration_expires_on, "
    "last_inspection_on, inspection_result, suitability_status, ended_at, ended_at_unknown, version"
)


def _row_to_enrollment(row) -> EnrollmentRecord:
    return EnrollmentRecord(
        id=row.id, driver_id=row.driver_id, driver_number=row.driver_number,
        started_at=str(row.started_at) if row.started_at is not None else None,
        started_at_unknown=bool(row.started_at_unknown),
        ended_at=str(row.ended_at) if row.ended_at is not None else None,
        ended_at_unknown=bool(row.ended_at_unknown),
        status=row.status, availability=row.availability, version=row.version,
    )


def _row_to_vehicle(row) -> VehicleRecord:
    return VehicleRecord(
        id=row.id, enrollment_id=row.enrollment_id, truck_number=row.truck_number,
        vin=row.vin, license_plate=row.license_plate, truck_year=row.truck_year,
        truck_make=row.truck_make,
        truck_weight=float(row.truck_weight) if row.truck_weight is not None else None,
        truck_value=float(row.truck_value) if row.truck_value is not None else None,
        registration_number=row.registration_number,
        registration_expires_on=str(row.registration_expires_on) if row.registration_expires_on is not None else None,
        last_inspection_on=str(row.last_inspection_on) if row.last_inspection_on is not None else None,
        inspection_result=row.inspection_result, suitability_status=row.suitability_status,
        ended_at=str(row.ended_at) if row.ended_at is not None else None,
        ended_at_unknown=bool(row.ended_at_unknown), version=row.version,
    )


def get_enrollment(enrollment_id: int) -> EnrollmentRecord | None:
    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        row = conn.execute(
            text(f"select {_ENROLLMENT_COLUMNS} from driver_enrollments where id = :id"),
            {"id": enrollment_id},
        ).first()
    return _row_to_enrollment(row) if row is not None else None


def list_enrollment_history(driver_id: int) -> list[EnrollmentRecord]:
    """All enrollments for a driver, newest first - Active one (if any)
    first by construction since a higher id is always more recent and
    there is at most one Active row per driver."""
    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        rows = conn.execute(
            text(f"select {_ENROLLMENT_COLUMNS} from driver_enrollments where driver_id = :driver_id order by id desc"),
            {"driver_id": driver_id},
        ).fetchall()
    return [_row_to_enrollment(r) for r in rows]


def get_current_vehicle(enrollment_id: int) -> VehicleRecord | None:
    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        row = conn.execute(
            text(
                f"select {_VEHICLE_COLUMNS} from driver_vehicle_history "
                "where enrollment_id = :enrollment_id and ended_at is null and not ended_at_unknown"
            ),
            {"enrollment_id": enrollment_id},
        ).first()
    return _row_to_vehicle(row) if row is not None else None


def list_vehicle_history(enrollment_id: int) -> list[VehicleRecord]:
    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        rows = conn.execute(
            text(f"select {_VEHICLE_COLUMNS} from driver_vehicle_history where enrollment_id = :enrollment_id order by id desc"),
            {"enrollment_id": enrollment_id},
        ).fetchall()
    return [_row_to_vehicle(r) for r in rows]
