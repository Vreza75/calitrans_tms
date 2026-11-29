from __future__ import annotations

"""Phase 10D-3 compliance/eligibility queries.

get_dispatch_eligibility implements the Sec2.4b resource-2/resource-3
FOR SHARE lock discipline when called with an open connection that is
already part of a lock-acquiring transaction (the shape 10D-4's
create_assignment/accept_assignment will use) - see its own docstring.
When called standalone (no conn - today's only caller, the driver-detail
projection) it is a plain unlocked read, correct for a point-in-time
display value, not a correctness-critical transactional check."""

from datetime import date

from sqlalchemy import text
from sqlalchemy.engine import Connection

import db_client
from application.compliance.models import (
    ComplianceAlertRecord,
    ComplianceItemRecord,
    ComplianceItemType,
    EligibilityResult,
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
        "select a.id, a.compliance_item_id, a.threshold_days, a.triggered_at, "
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
            id=r.id, compliance_item_id=r.compliance_item_id, threshold_days=r.threshold_days,
            triggered_at=str(r.triggered_at), acknowledged_at=str(r.acknowledged_at) if r.acknowledged_at else None,
            acknowledged_by=r.acknowledged_by,
        )
        for r in rows
    ]


def get_dispatch_eligibility(driver_id: int, *, conn: Connection | None = None) -> EligibilityResult:
    """Ineligible iff, for any item_type where compliance_item_types.
    is_mandatory_for_dispatch = true, the driver's current item for that
    type is missing, Pending Verification, Rejected, or past expires_on.
    A non-mandatory item type being expired/missing never blocks (plan
    Sec2.3, acceptance test 9).

    Lock discipline (plan Sec2.4b resources 2/3): when `conn` is supplied
    (the caller already holds the resource-1 driver_enrollments lock
    inside its own transaction - 10D-4's create_assignment/
    accept_assignment), the two reads below take FOR SHARE, serializing
    against a concurrent verify_compliance_item/reject/mandatory-flag-flip
    FOR UPDATE on the same rows until this transaction commits or rolls
    back - the eligibility result computed here cannot be invalidated
    mid-transaction. When `conn` is None (today's only caller - a
    read-only display projection), no lock is taken; it is a
    point-in-time value, not a transactional guarantee, and must not be
    used as the eligibility check inside a future write path."""
    owns_conn = conn is None
    if owns_conn:
        conn = db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect()
    lock = " for share" if not owns_conn else ""
    try:
        mandatory_types = [
            r[0]
            for r in conn.execute(
                text(f"select item_type from compliance_item_types where is_mandatory_for_dispatch = true{lock}")
            ).fetchall()
        ]
        if not mandatory_types:
            return EligibilityResult(eligible=True, blocking_item_types=[])

        current_rows = conn.execute(
            text(
                f"select item_type, status, expires_on from driver_compliance_items "
                f"where driver_id = :driver_id and item_type = any(:types) and is_current{lock}"
            ),
            {"driver_id": driver_id, "types": mandatory_types},
        ).fetchall()
        current_by_type = {r.item_type: r for r in current_rows}

        today = date.today()
        blocking = []
        for item_type in mandatory_types:
            row = current_by_type.get(item_type)
            if row is None:
                blocking.append(item_type)
            elif row.status in ("Pending Verification", "Rejected"):
                blocking.append(item_type)
            elif row.expires_on is not None and row.expires_on < today:
                blocking.append(item_type)

        return EligibilityResult(eligible=not blocking, blocking_item_types=sorted(blocking))
    finally:
        if owns_conn:
            conn.close()
