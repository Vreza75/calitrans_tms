from __future__ import annotations

from fastapi import APIRouter, Depends

from api.auth import READ_LOADS, require_auth, require_role
from api.schemas.drivers import (
    DriverContactUpdateIn,
    DriverCreateIn,
    DriverCreateOut,
    DriverOperationalOut,
    DriverOut,
    DriverProfileUpdateIn,
    DriverSensitiveOut,
)
from application.auth.models import AuthenticatedActor
from application.auth.permissions import Permission, has_permission, require_permission
from application.compliance.queries import get_dispatch_eligibility
from application.drivers.commands import create_driver, update_driver_contact, update_driver_profile
from application.drivers.queries import get_driver_detail, list_active_drivers, list_drivers
from application.exceptions import NotFoundError

router = APIRouter(prefix="/drivers", tags=["drivers"])


@router.get("/active", response_model=list[DriverOut], dependencies=[Depends(require_role(*READ_LOADS))])
def list_active_drivers_endpoint() -> list[DriverOut]:
    """Unaffected by Phase 10D-2 beyond the additive driver_id field -
    same shape, same authorization, same consumers (Dispatch Board)."""
    return [DriverOut.from_domain(driver) for driver in list_active_drivers()]


def _eligibility_summary(driver_id: int) -> str:
    """Project the authoritative decision and one non-sensitive reason."""
    result = get_dispatch_eligibility(driver_id)
    if result.decision == "ELIGIBLE":
        return "eligible"
    if result.decision == "UNCONFIGURED":
        return "unconfigured"
    for reason in result.blocking_reasons:
        if reason.code != "REQUIREMENTS_UNCONFIGURED":
            return f"ineligible:{reason.item_type or reason.code}"
    return "ineligible"


def _project(detail, actor: AuthenticatedActor):
    eligibility_summary = (
        _eligibility_summary(detail.driver_id)
        if has_permission(actor, Permission.DRIVER_COMPLIANCE_VIEW_SUMMARY)
        else "restricted"
    )
    if has_permission(actor, Permission.DRIVER_COMPLIANCE_VIEW_SENSITIVE):
        return DriverSensitiveOut.from_domain(detail, eligibility_summary=eligibility_summary)
    return DriverOperationalOut.from_domain(detail, eligibility_summary=eligibility_summary)


@router.get("", response_model=list[DriverOperationalOut] | list[DriverSensitiveOut])
def list_drivers_endpoint(
    search: str = "", actor: AuthenticatedActor = Depends(require_auth)
) -> list:
    require_permission(actor, Permission.DRIVER_OPERATIONAL_VIEW)
    return [_project(d, actor) for d in list_drivers(search=search)]


@router.get("/{driver_id}", response_model=DriverOperationalOut | DriverSensitiveOut)
def get_driver_endpoint(driver_id: int, actor: AuthenticatedActor = Depends(require_auth)):
    require_permission(actor, Permission.DRIVER_OPERATIONAL_VIEW)
    detail = get_driver_detail(driver_id)
    if detail is None:
        raise NotFoundError(f"Driver {driver_id} not found.")
    return _project(detail, actor)


@router.post("", response_model=DriverCreateOut)
def create_driver_endpoint(payload: DriverCreateIn, actor: AuthenticatedActor = Depends(require_auth)) -> DriverCreateOut:
    result = create_driver(actor=actor, **payload.model_dump())
    return DriverCreateOut(**result.__dict__)


@router.patch("/{driver_id}/profile")
def update_driver_profile_endpoint(
    driver_id: int, payload: DriverProfileUpdateIn, actor: AuthenticatedActor = Depends(require_auth)
) -> dict:
    update_driver_profile(actor=actor, driver_id=driver_id, **payload.model_dump())
    return {"ok": True}


@router.patch("/{driver_id}/contact")
def update_driver_contact_endpoint(
    driver_id: int, payload: DriverContactUpdateIn, actor: AuthenticatedActor = Depends(require_auth)
) -> dict:
    update_driver_contact(actor=actor, driver_id=driver_id, **payload.model_dump())
    return {"ok": True}
