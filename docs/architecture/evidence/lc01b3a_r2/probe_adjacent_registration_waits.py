"""LC-01B.3A-R2, outside the four findings: do two neighbouring scripts also wait for schema_migrations with locks held?

Measures (changes nothing in the product) the M-02 migration through the actual runner, and M-01's destructive
rollback, each for 5 s with schema_migrations blocked and no lock_timeout. Run like probe_r2_findings.py.
Uses INBOX_CERTIFICATION_DATABASE_URL as issued by scripts/certify_partitioned.py.
"""
import sys
import threading
import time

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox import m01_support as support
from tests.integration.operations_inbox import test_m01_ledger_migration as migration_tests


@pytest.mark.parametrize("script", ["M-02 through the runner", "M-01 destructive rollback"])
def test_wait(script):
    ledger = support.open_ledger(history_from=None)
    if script.startswith("M-02"):
        with ledger.engine.begin() as c:
            ledger.privileged(c)
            c.execute(text("delete from schema_migrations where filename = 'row_revision_migration.sql'"))
    blocker, tx = migration_tests.block_registration(ledger, "table lock")
    out = {}
    if script.startswith("M-02"):
        thread, out = migration_tests.runner_in_background(ledger)
    else:
        def run():
            with ledger.engine.begin() as c:
                out["pid"] = migration_tests.backend_pid(c)
                support.guarded_rollback_drop(c, ledger.owned)
        thread = threading.Thread(target=run)
        thread.start()
    time.sleep(5)
    with ledger.engine.connect() as c:
        held = c.execute(text(
            "select string_agg(distinct t.relname || ' ' || l.mode, ', ') from pg_locks l join pg_class t on t.oid = l.relation"
            " where l.pid = :p and l.granted and t.relname in ('app_users', 'loads', 'order_intake', 'order_intake_drafts')"
            " and l.mode = 'AccessExclusiveLock'"), {"p": out["pid"]}).scalar()
        wait = c.execute(text("select wait_event_type || '/' || wait_event || ' in: ' || right(btrim(query, E' \\n;'), 75)"
                              " from pg_stat_activity where pid = :p"), {"p": out["pid"]}).scalar()
    print(f"PROBE {script}: after 5 s waiting {thread.is_alive()} ({wait}); holding {held}", file=sys.__stdout__, flush=True)
    tx.rollback()
    blocker.close()
    thread.join(20)
    ledger.cleanup()
