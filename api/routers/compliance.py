from __future__ import annotations

from fastapi import APIRouter, Depends

from api.auth import require_auth
from api.schemas.compliance import (
    ComplianceAlertOut,
    ComplianceItemDetailOut,
    ComplianceItemSummaryOut,
    ComplianceItemTypeOut,
    EligibilityOut,
    SetItemTypeMandatoryIn,
    UpsertComplianceItemIn,
    UpsertComplianceItemOut,
    VerifyComplianceItemIn,
    VerifyComplianceItemOut,
    VerifySuitabilityIn,
    VerifySuitabilityOut,
)
from application.auth.models import AuthenticatedActor
from application.auth.permissions import Permission, has_permission, require_permission
from application.compliance.commands import (
    set_item_type_mandatory,
    upsert_compliance_item,
    verify_compliance_item,
    verify_vehicle_suitability,
)
from application.compliance.queries import (
    get_dispatch_eligibility,
    list_compliance_alerts,
    list_compliance_items,
    list_item_types,
)

router = APIRouter(tags=["compliance"])


@router.get("/compliance/item-types", response_model=list[ComplianceItemTypeOut])
def list_item_types_endpoint(actor: AuthenticatedActor = Depends(require_auth)) -> list[ComplianceItemTypeOut]:
    require_permission(actor, Permission.DRIVER_COMPLIANCE_VIEW_SUMMARY)
    return [ComplianceItemTypeOut.from_domain(t) for t in list_item_types()]


@router.get(
    "/drivers/{driver_id}/compliance",
    response_model=list[ComplianceItemSummaryOut] | list[ComplianceItemDetailOut],
)
def list_driver_compliance_endpoint(driver_id: int, actor: AuthenticatedActor = Depends(require_auth)) -> list:
    require_permission(actor, Permission.DRIVER_COMPLIANCE_VIEW_SUMMARY)
    items = [item for item in list_compliance_items(driver_id) if item.is_current]
    if has_permission(actor, Permission.DRIVER_COMPLIANCE_VIEW_SENSITIVE):
        return [ComplianceItemDetailOut.from_domain(item) for item in items]
    return [ComplianceItemSummaryOut.from_domain(item) for item in items]


@router.get("/drivers/{driver_id}/compliance/history", response_model=list[ComplianceItemDetailOut])
def list_driver_compliance_history_endpoint(
    driver_id: int, item_type: str | None = None, actor: AuthenticatedActor = Depends(require_auth)
) -> list[ComplianceItemDetailOut]:
    """Full renewal/document history (current + superseded cycles) -
    dates and identifiers, so DRIVER_COMPLIANCE_VIEW_SENSITIVE only."""
    require_permission(actor, Permission.DRIVER_COMPLIANCE_VIEW_SENSITIVE)
    return [ComplianceItemDetailOut.from_domain(item) for item in list_compliance_items(driver_id, item_type=item_type)]


@router.get("/drivers/{driver_id}/compliance/alerts", response_model=list[ComplianceAlertOut])
def list_driver_compliance_alerts_endpoint(
    driver_id: int, unacknowledged_only: bool = False, actor: AuthenticatedActor = Depends(require_auth)
) -> list[ComplianceAlertOut]:
    """90/60/30-day expiration alerts (threshold_days, triggered_at,
    acknowledgement) - dates, so DRIVER_COMPLIANCE_VIEW_SENSITIVE only,
    same tier as the history endpoint above. Thin wrapper over the
    already-certified application.compliance.queries::list_compliance_alerts
    (10D-3) - no new business logic."""
    require_permission(actor, Permission.DRIVER_COMPLIANCE_VIEW_SENSITIVE)
    alerts = list_compliance_alerts(driver_id=driver_id, unacknowledged_only=unacknowledged_only)
    return [ComplianceAlertOut.from_domain(a) for a in alerts]


@router.post("/drivers/{driver_id}/compliance", response_model=UpsertComplianceItemOut)
def upsert_driver_compliance_endpoint(
    driver_id: int, payload: UpsertComplianceItemIn, actor: AuthenticatedActor = Depends(require_auth)
) -> UpsertComplianceItemOut:
    result = upsert_compliance_item(actor=actor, driver_id=driver_id, **payload.model_dump())
    return UpsertComplianceItemOut(**result.__dict__)


@router.post("/compliance/{item_id}/verify", response_model=VerifyComplianceItemOut)
def verify_compliance_item_endpoint(
    item_id: int, payload: VerifyComplianceItemIn, actor: AuthenticatedActor = Depends(require_auth)
) -> VerifyComplianceItemOut:
    result = verify_compliance_item(actor=actor, item_id=item_id, **payload.model_dump())
    return VerifyComplianceItemOut(**result.__dict__)


@router.post("/vehicle-history/{vehicle_history_id}/suitability", response_model=VerifySuitabilityOut)
def verify_vehicle_suitability_endpoint(
    vehicle_history_id: int, payload: VerifySuitabilityIn, actor: AuthenticatedActor = Depends(require_auth)
) -> VerifySuitabilityOut:
    result = verify_vehicle_suitability(actor=actor, vehicle_history_id=vehicle_history_id, **payload.model_dump())
    return VerifySuitabilityOut(**result.__dict__)


@router.post("/compliance/item-types/{item_type}/mandatory")
def set_item_type_mandatory_endpoint(
    item_type: str, payload: SetItemTypeMandatoryIn, actor: AuthenticatedActor = Depends(require_auth)
) -> dict:
    set_item_type_mandatory(actor=actor, item_type=item_type, **payload.model_dump())
    return {"ok": True}


@router.get("/drivers/{driver_id}/eligibility", response_model=EligibilityOut)
def get_driver_eligibility_endpoint(
    driver_id: int, actor: AuthenticatedActor = Depends(require_auth)
) -> EligibilityOut:
    """blocking_item_types is category names only, no dates/identifiers -
    safe at the DRIVER_COMPLIANCE_VIEW_SUMMARY tier (plan Sec2.8)."""
    require_permission(actor, Permission.DRIVER_COMPLIANCE_VIEW_SUMMARY)
    return EligibilityOut.from_domain(get_dispatch_eligibility(driver_id))
