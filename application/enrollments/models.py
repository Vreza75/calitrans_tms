from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EnrollmentRecord:
    id: int
    driver_id: int
    driver_number: int
    started_at: str | None
    started_at_unknown: bool
    ended_at: str | None
    ended_at_unknown: bool
    status: str
    availability: str
    version: int


@dataclass(frozen=True)
class VehicleRecord:
    id: int
    enrollment_id: int
    truck_number: str | None
    vin: str | None
    license_plate: str | None
    truck_year: int | None
    truck_make: str | None
    truck_weight: float | None
    truck_value: float | None
    registration_number: str | None
    registration_expires_on: str | None
    last_inspection_on: str | None
    inspection_result: str | None
    suitability_status: str
    ended_at: str | None
    ended_at_unknown: bool
    version: int


@dataclass(frozen=True)
class CreateEnrollmentResult:
    enrollment_id: int
    driver_number: int


@dataclass(frozen=True)
class ReplaceTruckResult:
    new_vehicle_history_id: int
    ended_vehicle_history_id: int | None
    new_enrollment_version: int
