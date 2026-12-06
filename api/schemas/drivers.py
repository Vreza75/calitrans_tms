from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from application.drivers.models import ActiveDriver, DriverDetail


class DriverOut(BaseModel):
    driver_name: str
    phone: str
    truck_number: str
    driver_id: int | None = None

    @classmethod
    def from_domain(cls, driver: ActiveDriver) -> "DriverOut":
        return cls(**driver.__dict__)


class DriverOperationalOut(BaseModel):
    """DRIVER_OPERATIONAL_VIEW shape - no DOB, no license number, no
    vehicle registration/inspection detail, never motive_password.
    eligibility_summary is eligible, unconfigured, ineligible with an
    optional category, or restricted for roles without compliance-summary
    permission. It never contains identifiers or dates."""

    driver_id: int
    driver_name: str
    phone: str
    email: str
    enrollment_id: int | None
    driver_number: int | None
    enrollment_status: str | None
    availability: str | None
    enrollment_version: int | None
    vehicle_truck_number: str | None
    updated_at: str | None
    eligibility_summary: str

    @classmethod
    def from_domain(cls, d: DriverDetail, *, eligibility_summary: str) -> "DriverOperationalOut":
        return cls(
            driver_id=d.driver_id, driver_name=d.driver_name, phone=d.phone, email=d.email,
            enrollment_id=d.enrollment_id, driver_number=d.driver_number,
            enrollment_status=d.enrollment_status, availability=d.availability,
            enrollment_version=d.enrollment_version, vehicle_truck_number=d.vehicle_truck_number,
            updated_at=d.updated_at, eligibility_summary=eligibility_summary,
        )


class DriverSensitiveOut(DriverOperationalOut):
    """Superset - requires DRIVER_COMPLIANCE_VIEW_SENSITIVE (manager/
    admin), per the approved Phase 10D permission matrix (plan Sec2.7/
    Sec2.8). Prior to 10D-3 this was gated by MASTER_DATA_EDIT as a
    documented stand-in with the same practical effect - corrected here
    now that the real permission exists."""

    carrier_id: int | None
    driver_license: str | None
    dob: str | None
    dashcam_number: str | None
    connector_type: str | None
    motive_id: str | None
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

    @classmethod
    def from_domain(cls, d: DriverDetail, *, eligibility_summary: str) -> "DriverSensitiveOut":
        return cls(
            driver_id=d.driver_id, driver_name=d.driver_name, phone=d.phone, email=d.email,
            enrollment_id=d.enrollment_id, driver_number=d.driver_number,
            enrollment_status=d.enrollment_status, availability=d.availability,
            enrollment_version=d.enrollment_version, vehicle_truck_number=d.vehicle_truck_number,
            updated_at=d.updated_at, eligibility_summary=eligibility_summary,
            carrier_id=d.carrier_id, driver_license=d.driver_license,
            dob=d.dob, dashcam_number=d.dashcam_number, connector_type=d.connector_type,
            motive_id=d.motive_id, vehicle_vin=d.vehicle_vin,
            vehicle_license_plate=d.vehicle_license_plate, vehicle_truck_year=d.vehicle_truck_year,
            vehicle_truck_make=d.vehicle_truck_make, vehicle_truck_weight=d.vehicle_truck_weight,
            vehicle_truck_value=d.vehicle_truck_value,
            vehicle_registration_number=d.vehicle_registration_number,
            vehicle_registration_expires_on=d.vehicle_registration_expires_on,
            vehicle_last_inspection_on=d.vehicle_last_inspection_on,
            vehicle_inspection_result=d.vehicle_inspection_result,
            vehicle_suitability_status=d.vehicle_suitability_status,
        )


class DriverCreateIn(BaseModel):
    """No driver_number field - Codex findings #1/#2: normal creation
    always assigns via nextval('driver_number_seq'); explicit numbering
    is reserved for the backfill script only, not this API."""

    model_config = ConfigDict(extra="forbid")

    driver_name: str
    phone: str = ""
    email: str = ""
    carrier_id: int | None = None
    enrollment_started_at: str | None = None
    enrollment_started_at_unknown: bool = False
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


class DriverCreateOut(BaseModel):
    driver_id: int
    enrollment_id: int
    driver_number: int
    vehicle_history_id: int | None


class DriverProfileUpdateIn(BaseModel):
    """expected_updated_at is required (Codex finding #3) - no default,
    a caller cannot omit the concurrency token."""

    expected_updated_at: str
    driver_name: str | None = None
    driver_license: str | None = None
    dob: str | None = None
    dashcam_number: str | None = None
    connector_type: str | None = None
    motive_id: str | None = None
    carrier_id: int | None = None


class DriverContactUpdateIn(BaseModel):
    expected_updated_at: str
    phone: str | None = None
    email: str | None = None
