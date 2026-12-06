from __future__ import annotations

import pandas as pd

from application.drivers.models import ActiveDriver, DriverDetail
from services.driver_roster_service import list_active_drivers as _list_active_drivers_df


def _clean_str(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value)


def _opt_str(value: object) -> str | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    return str(value)


def _opt_int(value: object) -> int | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    return int(value)


def _opt_float(value: object) -> float | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    return float(value)


def list_active_drivers() -> list[ActiveDriver]:
    """Active roster drivers for the Dispatch Board's assignment dropdown
    (Phase 10B) - no permission check at this boundary, same as
    list_loads/search_loads; the API route's require_role(*READ_LOADS) is
    the enforcement point."""
    df = _list_active_drivers_df()
    return [
        ActiveDriver(
            driver_name=_clean_str(row.get("driver_name")),
            phone=_clean_str(row.get("phone")),
            truck_number=_clean_str(row.get("truck_number")),
            driver_id=_opt_int(row.get("driver_id")),
        )
        for _, row in df.iterrows()
    ]


_DRIVER_DETAIL_SQL = """
    select d.id as driver_id, d.driver_name, d.phone, d.email, d.status as legacy_status,
           d.carrier_id, d.driver_license, d.dob, d.dashcam_number, d.connector_type,
           d.motive_id, d.updated_at,
           e.id as enrollment_id, e.driver_number, e.status as enrollment_status,
           e.availability, e.version as enrollment_version,
           v.truck_number as vehicle_truck_number, v.vin as vehicle_vin,
           v.license_plate as vehicle_license_plate, v.truck_year as vehicle_truck_year,
           v.truck_make as vehicle_truck_make, v.truck_weight as vehicle_truck_weight,
           v.truck_value as vehicle_truck_value, v.registration_number as vehicle_registration_number,
           v.registration_expires_on as vehicle_registration_expires_on,
           v.last_inspection_on as vehicle_last_inspection_on,
           v.inspection_result as vehicle_inspection_result,
           v.suitability_status as vehicle_suitability_status
    from drivers d
    left join lateral (
        select * from driver_enrollments e2
        where e2.driver_id = d.id
        order by (e2.status = 'Active') desc, e2.id desc
        limit 1
    ) e on true
    left join driver_vehicle_history v
        on v.enrollment_id = e.id and v.ended_at is null and not v.ended_at_unknown
    where d.id = :driver_id
"""


def _row_to_detail(row: dict) -> DriverDetail:
    return DriverDetail(
        driver_id=int(row["driver_id"]),
        driver_name=_clean_str(row.get("driver_name")),
        phone=_clean_str(row.get("phone")),
        email=_clean_str(row.get("email")),
        legacy_status=_clean_str(row.get("legacy_status")),
        carrier_id=_opt_int(row.get("carrier_id")),
        driver_license=_opt_str(row.get("driver_license")),
        dob=_opt_str(row.get("dob")),
        dashcam_number=_opt_str(row.get("dashcam_number")),
        connector_type=_opt_str(row.get("connector_type")),
        motive_id=_opt_str(row.get("motive_id")),
        updated_at=_opt_str(row.get("updated_at")),
        enrollment_id=_opt_int(row.get("enrollment_id")),
        driver_number=_opt_int(row.get("driver_number")),
        enrollment_status=_opt_str(row.get("enrollment_status")),
        availability=_opt_str(row.get("availability")),
        enrollment_version=_opt_int(row.get("enrollment_version")),
        vehicle_truck_number=_opt_str(row.get("vehicle_truck_number")),
        vehicle_vin=_opt_str(row.get("vehicle_vin")),
        vehicle_license_plate=_opt_str(row.get("vehicle_license_plate")),
        vehicle_truck_year=_opt_int(row.get("vehicle_truck_year")),
        vehicle_truck_make=_opt_str(row.get("vehicle_truck_make")),
        vehicle_truck_weight=_opt_float(row.get("vehicle_truck_weight")),
        vehicle_truck_value=_opt_float(row.get("vehicle_truck_value")),
        vehicle_registration_number=_opt_str(row.get("vehicle_registration_number")),
        vehicle_registration_expires_on=_opt_str(row.get("vehicle_registration_expires_on")),
        vehicle_last_inspection_on=_opt_str(row.get("vehicle_last_inspection_on")),
        vehicle_inspection_result=_opt_str(row.get("vehicle_inspection_result")),
        vehicle_suitability_status=_opt_str(row.get("vehicle_suitability_status")),
    )


def get_driver_detail(driver_id: int) -> DriverDetail | None:
    """Driver + current enrollment (Active if any, else most recent Ended)
    + that enrollment's current vehicle row. Read-only, no permission
    check here - the API route gates view access; the response schema
    layer (api/schemas/drivers.py) gates which fields of this are actually
    returned, per the caller's granted permission."""
    from sqlalchemy import text

    import db_client

    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        row = conn.execute(text(_DRIVER_DETAIL_SQL), {"driver_id": driver_id}).mappings().first()
    return _row_to_detail(dict(row)) if row is not None else None


def list_drivers(search: str = "") -> list[DriverDetail]:
    """Full roster (not status-filtered, unlike list_active_drivers) for
    the Phase 10D-2 driver management screen. search matches driver_name,
    case-insensitive, substring."""
    from sqlalchemy import text

    import db_client

    sql = (
        "select id from drivers where lower(driver_name) like :pattern order by driver_name"
        if search.strip()
        else "select id from drivers order by driver_name"
    )
    params = {"pattern": f"%{search.strip().lower()}%"} if search.strip() else {}

    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        ids = [r[0] for r in conn.execute(text(sql), params).fetchall()]

    results = []
    for driver_id in ids:
        detail = get_driver_detail(driver_id)
        if detail is not None:
            results.append(detail)
    return results
