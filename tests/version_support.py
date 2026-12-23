"""LC-01B.2 test support: a synthetic version token.

State-updating commands require the version (`updated_at`) the operator
opened. Unit tests with a mocked database pass this fixed, timezone-aware
value; the guard itself is exercised against real PostgreSQL in
tests/integration/operations_inbox/test_lc01b2_concurrency.py."""
from __future__ import annotations

from datetime import datetime, timezone

VERSION = datetime(2026, 12, 22, 16, 0, 0, 123456, tzinfo=timezone.utc)
VERSION_TEXT = "2026-12-22T16:00:00.123456Z"


# --- integration helpers (disposable PostgreSQL only) --------------------------
#
# Suites that test something other than concurrency (customer authority,
# movement approval, authorization) act like an operator who opened the
# record immediately before acting: they send its *current* version. The
# stale, missing and competing cases are test_lc01b2_concurrency.py's job.

def current_load_version(conn_or_engine, load_id) -> str:
    """The load's current `updated_at` as the API serializes it (full
    precision, with offset). For a load that does not exist, a well-formed
    token, so the request reaches the command and its not-found handling."""
    from sqlalchemy import text

    def read(conn):
        return conn.execute(text("select updated_at from loads where id = cast(:id as bigint)"),
                            {"id": str(load_id)}).scalar()

    if hasattr(conn_or_engine, "dispose"):  # an Engine
        with conn_or_engine.connect() as conn:
            value = read(conn)
    else:  # a Connection
        value = read(conn_or_engine)
    return value.isoformat() if value is not None else VERSION_TEXT


def current_review_status(conn_or_engine, work_item_id) -> str:
    from sqlalchemy import text

    statement = text("select coalesce(review_status, '') from order_intake where id = cast(:id as bigint)")
    if hasattr(conn_or_engine, "dispose"):
        with conn_or_engine.connect() as conn:
            value = conn.execute(statement, {"id": str(work_item_id)}).scalar()
    else:
        value = conn_or_engine.execute(statement, {"id": str(work_item_id)}).scalar()
    return value if value is not None else ""


def with_current_version(engine, route: str, payload: dict, work_item_id=None) -> dict:
    """`payload` plus the contract field an operator acting now would send,
    unless the test already chose one (to test a stale or missing version)."""
    payload = dict(payload)
    if route in ("update-load", "link-load") and "expected_updated_at" not in payload:
        payload["expected_updated_at"] = current_load_version(engine, payload.get("load_id"))
    elif route == "close" and "expected_review_status" not in payload and work_item_id is not None:
        payload["expected_review_status"] = current_review_status(engine, work_item_id)
    return payload
