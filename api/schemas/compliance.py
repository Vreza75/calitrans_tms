from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, PositiveInt

from application.compliance.models import (
    ComplianceAlertRecord,
    ComplianceItemRecord,
    ComplianceItemType,
    EligibilityResult,
    effective_compliance_status,
)


class ComplianceItemTypeOut(BaseModel):
    item_type: str
    display_name: str
    is_mandatory_for_dispatch: bool
    description: str | None

    @classmethod
    def from_domain(cls, t: ComplianceItemType) -> "ComplianceItemTypeOut":
        return cls(**t.__dict__)


class ComplianceItemSummaryOut(BaseModel):
    """DRIVER_COMPLIANCE_VIEW_SUMMARY shape (plan Sec2.8) - item_type and
    a collapsed eligible/not boolean only. No identifier, no dates, no
    documents."""

    item_type: str
    is_current: bool
    eligible: bool

    @classmethod
    def from_domain(cls, item: ComplianceItemRecord) -> "ComplianceItemSummaryOut":
        expires_on = date.fromisoformat(item.expires_on) if item.expires_on else None
        eligible = effective_compliance_status(item.status, expires_on) == "Verified"
        return cls(item_type=item.item_type, is_current=item.is_current, eligible=eligible)


class ComplianceItemDetailOut(BaseModel):
    """DRIVER_COMPLIANCE_VIEW_SENSITIVE shape - full row."""

    id: int
    driver_id: int
    item_type: str
    identifier: str | None
    issued_on: str | None
    expires_on: str | None
    supersedes_item_id: int | None
    status: str
    effective_status: str
    is_current: bool
    verified_by: int | None
    verified_at: str | None
    version: int

    @classmethod
    def from_domain(cls, item: ComplianceItemRecord) -> "ComplianceItemDetailOut":
        expires_on = date.fromisoformat(item.expires_on) if item.expires_on else None
        return cls(**item.__dict__, effective_status=effective_compliance_status(item.status, expires_on))


class ComplianceAlertOut(BaseModel):
    id: int
    compliance_item_id: int
    item_type: str
    is_current: bool
    threshold_days: int
    triggered_at: str
    acknowledged_at: str | None
    acknowledged_by: int | None

    @classmethod
    def from_domain(cls, alert: ComplianceAlertRecord) -> "ComplianceAlertOut":
        return cls(**alert.__dict__)


class EligibilityBlockingReasonOut(BaseModel):
    code: str
    item_type: str | None


class EligibilityOut(BaseModel):
    eligible: bool
    blocking_item_types: list[str]
    decision: Literal["ELIGIBLE", "INELIGIBLE", "UNCONFIGURED"]
    blocking_reasons: list[EligibilityBlockingReasonOut]

    @classmethod
    def from_domain(cls, result: EligibilityResult) -> "EligibilityOut":
        return cls(eligible=result.eligible, blocking_item_types=result.blocking_item_types,
                   decision=result.decision, blocking_reasons=[EligibilityBlockingReasonOut(**r.__dict__) for r in result.blocking_reasons])


class UpsertComplianceItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_type: str
    expected_current_item_id: PositiveInt | None
    expected_current_version: PositiveInt | None
    identifier: str | None = None
    issued_on: str | None = None
    expires_on: str | None = None


class UpsertComplianceItemOut(BaseModel):
    item_id: int
    supersedes_item_id: int | None


class VerifyComplianceItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    decision: str


class VerifyComplianceItemOut(BaseModel):
    item_id: int
    new_version: int


class VerifySuitabilityIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    decision: str


class VerifySuitabilityOut(BaseModel):
    vehicle_history_id: int
    new_version: int


class SetItemTypeMandatoryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_is_mandatory: bool
    is_mandatory: bool
