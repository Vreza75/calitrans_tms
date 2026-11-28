from __future__ import annotations

from fastapi import APIRouter, Depends

from api.auth import require_auth
from api.schemas.enrollments import (
    CreateEnrollmentIn,
    CreateEnrollmentOut,
    EndEnrollmentIn,
    EnrollmentOut,
    ReplaceTruckIn,
    ReplaceTruckOut,
    SetAvailabilityIn,
)
from application.auth.models import AuthenticatedActor
from application.enrollments.commands import create_enrollment, end_enrollment, replace_truck, set_driver_availability
from application.enrollments.queries import list_enrollment_history

router = APIRouter(tags=["enrollments"])


@router.post("/drivers/{driver_id}/enrollments", response_model=CreateEnrollmentOut)
def create_enrollment_endpoint(
    driver_id: int, payload: CreateEnrollmentIn, actor: AuthenticatedActor = Depends(require_auth)
) -> CreateEnrollmentOut:
    result = create_enrollment(actor=actor, driver_id=driver_id, **payload.model_dump())
    return CreateEnrollmentOut(**result.__dict__)


@router.get("/drivers/{driver_id}/enrollments", response_model=list[EnrollmentOut])
def list_enrollment_history_endpoint(
    driver_id: int, actor: AuthenticatedActor = Depends(require_auth)
) -> list[EnrollmentOut]:
    from application.auth.permissions import Permission, require_permission

    require_permission(actor, Permission.DRIVER_OPERATIONAL_VIEW)
    return [EnrollmentOut.from_domain(e) for e in list_enrollment_history(driver_id)]


@router.post("/enrollments/{enrollment_id}/end")
def end_enrollment_endpoint(
    enrollment_id: int, payload: EndEnrollmentIn, actor: AuthenticatedActor = Depends(require_auth)
) -> dict:
    end_enrollment(actor=actor, enrollment_id=enrollment_id, **payload.model_dump())
    return {"ok": True}


@router.post("/enrollments/{enrollment_id}/availability")
def set_availability_endpoint(
    enrollment_id: int, payload: SetAvailabilityIn, actor: AuthenticatedActor = Depends(require_auth)
) -> dict:
    set_driver_availability(actor=actor, enrollment_id=enrollment_id, **payload.model_dump())
    return {"ok": True}


@router.post("/enrollments/{enrollment_id}/replace-truck", response_model=ReplaceTruckOut)
def replace_truck_endpoint(
    enrollment_id: int, payload: ReplaceTruckIn, actor: AuthenticatedActor = Depends(require_auth)
) -> ReplaceTruckOut:
    result = replace_truck(actor=actor, enrollment_id=enrollment_id, **payload.model_dump())
    return ReplaceTruckOut(**result.__dict__)
