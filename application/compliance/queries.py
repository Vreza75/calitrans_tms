from __future__ import annotations

"""Phase 10D-3 compliance/eligibility queries.

get_dispatch_eligibility implements the Sec2.4b resource-2/resource-3
FOR SHARE lock discipline when called with an open connection that is
already part of a lock-acquiring transaction (the shape 10D-4's
create_assignment/accept_assignment will use) - see its own docstring.
When called standalone (no conn - today's only caller, the driver-detail
projection) it is a plain unlocked read, correct for a point-in-time
display value, not a correctness-critical transactional check."""

from sqlalchemy import text
from sqlalchemy.engine import Connection

import db_client
from application.compliance.models import (
    ComplianceAlertRecord,
    ComplianceItemRecord,
    ComplianceItemType,
    EligibilityBlockingReason,
    EligibilityResult,
    effective_compliance_status,
)

_ITEM_COLUMNS = (
    "id, driver_id, item_type, identifier, issued_on, expires_on, supersedes_item_id, "
    "status, is_current, verified_by, verified_at, version"
)


def _row_to_item(row) -> ComplianceItemRecord:
    return ComplianceItemRecord(
        id=row.id, driver_id=row.driver_id, item_type=row.item_type, identifier=row.identifier,
        issued_on=str(row.issued_on) if row.issued_on is not None else None,
        expires_on=str(row.expires_on) if row.expires_on is not None else None,
        supersedes_item_id=row.supersedes_item_id, status=row.status, is_current=bool(row.is_current),
        verified_by=row.verified_by,
        verified_at=str(row.verified_at) if row.verified_at is not None else None,
        version=row.version,
    )


def list_item_types() -> list[ComplianceItemType]:
    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        rows = conn.execute(
            text("select item_type, display_name, is_mandatory_for_dispatch, description "
                 "from compliance_item_types order by item_type")
        ).fetchall()
    return [
        ComplianceItemType(
            item_type=r.item_type, display_name=r.display_name,
            is_mandatory_for_dispatch=bool(r.is_mandatory_for_dispatch), description=r.description,
        )
        for r in rows
    ]


def list_compliance_items(driver_id: int, *, item_type: str | None = None) -> list[ComplianceItemRecord]:
    """All compliance items for a driver (current and historical renewal
    cycles), newest first - this IS the renewal/document history: a
    renewal's supersedes_item_id chains back to the cycle it replaced."""
    sql = f"select {_ITEM_COLUMNS} from driver_compliance_items where driver_id = :driver_id"
    params: dict = {"driver_id": driver_id}
    if item_type is not None:
        sql += " and item_type = :item_type"
        params["item_type"] = item_type
    sql += " order by id desc"

    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return [_row_to_item(r) for r in rows]


def get_current_compliance_item(driver_id: int, item_type: str) -> ComplianceItemRecord | None:
    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        row = conn.execute(
            text(
                f"select {_ITEM_COLUMNS} from driver_compliance_items "
                "where driver_id = :driver_id and item_type = :item_type and is_current"
            ),
            {"driver_id": driver_id, "item_type": item_type},
        ).first()
    return _row_to_item(row) if row is not None else None


def list_compliance_alerts(*, driver_id: int | None = None, unacknowledged_only: bool = True) -> list[ComplianceAlertRecord]:
    sql = (
        "select a.id, a.compliance_item_id, i.item_type, i.is_current, a.threshold_days, a.triggered_at, "
        "a.acknowledged_at, a.acknowledged_by "
        "from driver_compliance_alerts a join driver_compliance_items i on i.id = a.compliance_item_id "
        "where 1 = 1"
    )
    params: dict = {}
    if driver_id is not None:
        sql += " and i.driver_id = :driver_id"
        params["driver_id"] = driver_id
    if unacknowledged_only:
        sql += " and a.acknowledged_at is null"
    sql += " order by a.threshold_days asc, a.triggered_at asc"

    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return [
        ComplianceAlertRecord(
            id=r.id, compliance_item_id=r.compliance_item_id, item_type=r.item_type,
            is_current=r.is_current, threshold_days=r.threshold_days,
            triggered_at=str(r.triggered_at), acknowledged_at=str(r.acknowledged_at) if r.acknowledged_at else None,
            acknowledged_by=r.acknowledged_by,
        )
        for r in rows
    ]


def get_dispatch_eligibility(driver_id: int, *, conn: Connection | None = None) -> EligibilityResult:
    """Evaluate under enrollment -> vehicle -> item -> type -> configuration locks.

    A supplied connection must be in the caller's transaction; future write
    callers retain these locks through their own commit. Standalone callers use
    the same evaluator and release locks when the read transaction ends.
    """
    if conn is None:
        with db_client.get_engine(db_client.get_secret("DATABASE_URL")).begin() as read_conn:
            return _evaluate_dispatch_eligibility(driver_id, conn=read_conn, lock=True)
    return _evaluate_dispatch_eligibility(driver_id, conn=conn, lock=True)


def _evaluate_dispatch_eligibility(driver_id: int, *, conn: Connection, lock: bool) -> EligibilityResult:
    """Shared evaluator; unlocked reads are only for transactional event snapshots."""
    share = " for share" if lock else ""

    reasons: list[EligibilityBlockingReason] = []
    enrollment = conn.execute(text(
        "select id, availability from driver_enrollments where driver_id=:driver_id and status='Active'" + share
    ), {"driver_id": driver_id}).first()
    if enrollment is None:
        reasons.append(EligibilityBlockingReason("NO_ACTIVE_ENROLLMENT"))
    else:
        if enrollment.availability != "Active":
            reasons.append(EligibilityBlockingReason("DRIVER_INACTIVE"))
        vehicle = conn.execute(text(
            "select suitability_status from driver_vehicle_history where enrollment_id=:id "
            "and ended_at is null and not ended_at_unknown" + share
        ), {"id": enrollment.id}).first()
        if vehicle is None:
            reasons.append(EligibilityBlockingReason("NO_CURRENT_VEHICLE"))
        elif vehicle.suitability_status != "Verified":
            reasons.append(EligibilityBlockingReason(
                "VEHICLE_REJECTED" if vehicle.suitability_status == "Rejected" else "VEHICLE_UNVERIFIED"
            ))

    current_rows = conn.execute(text(
        "select item_type, status, expires_on from driver_compliance_items "
        "where driver_id=:driver_id and is_current order by item_type" + share
    ), {"driver_id": driver_id}).fetchall()
    # Protect against new or removed requirement types as well as updates to
    # existing rows; row locks alone cannot lock a not-yet-inserted type.
    if lock:
        conn.execute(text("lock table compliance_item_types in share mode"))
    types = conn.execute(text(
        "select item_type, is_mandatory_for_dispatch from compliance_item_types order by item_type" + share
    )).fetchall()
    configured = conn.execute(text(
        "select approved from compliance_requirement_configuration where singleton" + share
    )).scalar_one_or_none() is True
    current_by_type = {r.item_type: r for r in current_rows}
    blocking: list[str] = []
    for item in types:
        if not item.is_mandatory_for_dispatch:
            continue
        row = current_by_type.get(item.item_type)
        code = None
        if row is None:
            code = "COMPLIANCE_MISSING"
        else:
            status = effective_compliance_status(row.status, row.expires_on)
            if status == "Rejected":
                code = "COMPLIANCE_REJECTED"
            elif status == "Expired":
                code = "COMPLIANCE_EXPIRED"
            elif status != "Verified":
                code = "COMPLIANCE_UNVERIFIED"
        if code:
            blocking.append(item.item_type)
            reasons.append(EligibilityBlockingReason(code, item.item_type))

    known_blockers = bool(reasons)
    if not configured:
        reasons.append(EligibilityBlockingReason("REQUIREMENTS_UNCONFIGURED"))
    decision = "INELIGIBLE" if known_blockers else ("ELIGIBLE" if configured else "UNCONFIGURED")
    return EligibilityResult(eligible=decision == "ELIGIBLE", blocking_item_types=sorted(blocking),
                             decision=decision, blocking_reasons=reasons)
