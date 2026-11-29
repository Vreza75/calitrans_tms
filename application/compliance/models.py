from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ComplianceItemType:
    item_type: str
    display_name: str
    is_mandatory_for_dispatch: bool
    description: str | None


@dataclass(frozen=True)
class ComplianceItemRecord:
    id: int
    driver_id: int
    item_type: str
    identifier: str | None
    issued_on: str | None
    expires_on: str | None
    supersedes_item_id: int | None
    status: str
    is_current: bool
    verified_by: int | None
    verified_at: str | None
    version: int


@dataclass(frozen=True)
class ComplianceAlertRecord:
    id: int
    compliance_item_id: int
    threshold_days: int
    triggered_at: str
    acknowledged_at: str | None
    acknowledged_by: int | None


@dataclass(frozen=True)
class UpsertComplianceItemResult:
    item_id: int
    supersedes_item_id: int | None


@dataclass(frozen=True)
class VerifyComplianceItemResult:
    item_id: int
    new_version: int


@dataclass(frozen=True)
class VerifySuitabilityResult:
    vehicle_history_id: int
    new_version: int


@dataclass(frozen=True)
class EligibilityResult:
    """get_dispatch_eligibility's return shape. blocking_item_types is
    empty exactly when eligible is True - never both populated and
    eligible, never eligible False with an empty list."""

    eligible: bool
    blocking_item_types: list[str]


@dataclass(frozen=True)
class AlertSweepResult:
    checked_thresholds: int
    alerts_created: int
