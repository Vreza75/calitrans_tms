from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from application.enrollments.models import EnrollmentRecord, VehicleRecord


class EnrollmentOut(BaseModel):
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

    @classmethod
    def from_domain(cls, e: EnrollmentRecord) -> "EnrollmentOut":
        return cls(**e.__dict__)


class VehicleRecordOut(BaseModel):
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

    @classmethod
    def from_domain(cls, v: VehicleRecord) -> "VehicleRecordOut":
        return cls(**v.__dict__)


class CreateEnrollmentIn(BaseModel):
    """No driver_number field - see DriverCreateIn's docstring."""

    model_config = ConfigDict(extra="forbid")

    started_at: str | None = None
    started_at_unknown: bool = False


class CreateEnrollmentOut(BaseModel):
    enrollment_id: int
    driver_number: int


class EndEnrollmentIn(BaseModel):
    expected_version: int
    ended_at: str | None = None
    ended_at_unknown: bool = False


class SetAvailabilityIn(BaseModel):
    expected_version: int
    availability: str


class ReplaceTruckIn(BaseModel):
    expected_enrollment_version: int
    truck_number: str | None = None
    vin: str | None = None
    license_plate: str | None = None
    truck_year: int | None = None
    truck_make: str | None = None
    truck_weight: float | None = None
    truck_value: float | None = None
    registration_number: str | None = None
    registration_expires_on: str | None = None
    last_inspection_on: str | None = None
    inspection_result: str | None = None


class ReplaceTruckOut(BaseModel):
    new_vehicle_history_id: int
    ended_vehicle_history_id: int | None
    new_enrollment_version: int
