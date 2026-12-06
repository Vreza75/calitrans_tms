from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ActiveDriver:
    """Phase 10B: a roster driver available for Dispatch Board assignment.
    driver_id added in Phase 10D-2 (additive, defaults to None) so callers
    can resolve by id instead of the ambiguous name string - see
    services/driver_roster_service.py for why current_enrollment_id is
    deliberately not included here."""

    driver_name: str
    phone: str
    truck_number: str
    driver_id: int | None = None


@dataclass(frozen=True)
class DriverDetail:
    """Full driver record for the Phase 10D-2 driver management surface.
    Never includes motive_password - no field exists for it, by
    construction. enrollment_* / vehicle_* fields are the driver's current
    enrollment (Active if one exists, else the most recent Ended one) and
    that enrollment's current vehicle-history row - both null if the
    driver has never been enrolled."""

    driver_id: int
    driver_name: str
    phone: str
    email: str
    legacy_status: str
    carrier_id: int | None
    driver_license: str | None
    dob: str | None
    dashcam_number: str | None
    connector_type: str | None
    motive_id: str | None
    updated_at: str | None
    enrollment_id: int | None
    driver_number: int | None
    enrollment_status: str | None
    availability: str | None
    enrollment_version: int | None
    vehicle_truck_number: str | None
    vehicle_vin: str | None
    vehicle_license_plate: str | None
    vehicle_truck_year: int | None
    vehicle_truck_make: str | None
    vehicle_truck_weight: float | None
    vehicle_truck_value: float | None
    vehicle_registration_number: str | None
    vehicle_registration_expires_on: str | None
    vehicle_last_inspection_on: str | None
    vehicle_inspection_result: str | None
    vehicle_suitability_status: str | None


@dataclass(frozen=True)
class CreateDriverResult:
    driver_id: int
    enrollment_id: int
    driver_number: int
    vehicle_history_id: int | None
