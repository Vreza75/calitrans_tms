"""LC-01B.2 / M-02 test support: synthetic row revisions.

State-updating commands require the row revision (`row_revision`,
database/row_revision_migration.sql) the operator opened. Unit tests with a
mocked database pass this fixed value; the guard itself is exercised
against real PostgreSQL in
tests/integration/operations_inbox/test_lc01b2_concurrency.py and
tests/integration/operations_inbox/test_lc01b2_p2_closure.py."""
from __future__ import annotations

REVISION = 7
REVISION_TEXT = "7"


# --- integration helpers (disposable PostgreSQL only) --------------------------
#
# Suites that test something other than concurrency (customer authority,
# movement approval, authorization) act like an operator who opened the
# record immediately before acting: they send its *current* revision. The
# stale, missing and competing cases are the LC-01B.2 suites' job.

def _scalar(conn_or_engine, sql: str, params: dict):
    from sqlalchemy import text

    if hasattr(conn_or_engine, "dispose"):  # an Engine
        with conn_or_engine.connect() as conn:
            return conn.execute(text(sql), params).scalar()
    return conn_or_engine.execute(text(sql), params).scalar()


def current_load_revision(conn_or_engine, load_id) -> str:
    """The load's current row_revision as the API serializes it (a decimal
    string). For a load that does not exist, a well-formed revision, so the
    request reaches the command and its not-found handling."""
    value = _scalar(conn_or_engine, "select row_revision from loads where id = cast(:id as bigint)",
                    {"id": str(load_id)})
    return str(value) if value is not None else "1"


def current_work_item_revision(conn_or_engine, work_item_id) -> str:
    value = _scalar(conn_or_engine, "select row_revision from order_intake where id = cast(:id as bigint)",
                    {"id": str(work_item_id)})
    return str(value) if value is not None else "1"


def with_current_revisions(engine, route: str, payload: dict, work_item_id=None) -> dict:
    """`payload` plus the contract fields an operator acting now would send,
    unless the test already chose them (to test a stale or missing one)."""
    payload = dict(payload)
    if route in ("update-load", "link-load", "close") and work_item_id is not None:
        payload.setdefault("expected_row_revision", current_work_item_revision(engine, work_item_id))
    if route in ("update-load", "link-load"):
        payload.setdefault("expected_load_row_revision", current_load_revision(engine, payload.get("load_id")))
    return payload
