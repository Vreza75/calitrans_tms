"""M-01 (LC-01B.3A): migration safety on disposable PostgreSQL.

Exercises the committed migration file and the rollback scripts committed
(commented) at its end, which tests/test_m01_record_sync.py keeps identical to
the certified canonical record:

- the runner applies M-01 right after M-02 and records it once;
- re-running the forward script changes nothing (no second first boundary);
- the forward script locks only app_users (SHARE ROW EXCLUSIVE) besides its own
  tables, never blocks a command's account check, and when an account writer
  holds app_users it refuses within its budget (55P03) creating nothing;
- the default rollback deregisters only and keeps every row; the runner then
  re-applies it without change;
- the destructive rollback refuses while a command's account check is in
  flight, otherwise takes ACCESS EXCLUSIVE up front and removes the ledger;
  re-application records a new first boundary, so an id that ran before the
  drop can never run again or be reported as not executed.

Every test runs in a database this process exclusively owns (m01_support);
the destructive rollback runs only through its ownership-checked helper.
"""
from __future__ import annotations

import os
import time

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox.harness import reset_scratch_schema
from tests.integration.operations_inbox.m01_support import (
    FORWARD,
    guarded_rollback_drop,
    guarded_rollback_retain,
    open_ledger,
    sqlstate,
    uuid7,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

LEDGER_TABLES = {"command_requests", "command_ledger_boundaries", "command_request_resolutions"}


@pytest.fixture
def ledger():
    handle = open_ledger(history_from=None)
    yield handle
    reset_scratch_schema(handle.url)              # always leave the target migrated
    handle.cleanup()


def ledger_present(ledger) -> bool:
    return ledger.scalar("select to_regclass('command_requests') is not null"
                         " and to_regclass('command_ledger_boundaries') is not null"
                         " and to_regclass('command_request_resolutions') is not null")


def own_table_locks(conn) -> dict[str, set[str]]:
    rows = conn.execute(text(
        "select c.relname, l.mode from pg_locks l join pg_class c on c.oid = l.relation"
        " where l.pid = pg_backend_pid() and c.relkind = 'r' and c.relname not like 'pg_%'")).all()
    modes: dict[str, set[str]] = {}
    for relation, mode in rows:
        modes.setdefault(relation, set()).add(mode)
    return modes


def test_the_runner_applies_m01_right_after_m02_and_records_it_once(ledger):
    with ledger.engine.connect() as c:
        order = c.execute(text("select filename from schema_migrations where filename in"
                               " ('row_revision_migration.sql', 'command_request_ledger_migration.sql') order by id"
                               )).scalars().all()
        functions = set(c.execute(text(
            "select proname from pg_proc where proname in ('command_request_claim', 'command_request_close',"
            " 'command_request_lookup', 'command_ledger_record_boundary', 'command_request_resolve',"
            " 'command_request_enter_ledger', 'command_request_leave_ledger')")).scalars().all())
        first = c.execute(text("select reason, recorded_by from command_ledger_boundaries order by id limit 1")).one()
    assert order == ["row_revision_migration.sql", "command_request_ledger_migration.sql"]
    assert ledger_present(ledger) and len(functions) == 7
    assert tuple(first) == ("ledger_created", None)


def test_re_running_the_forward_script_changes_nothing(ledger):
    before = ledger.boundary_count()
    rid = uuid7()
    ledger.set_boundary("now() - interval '1 hour'")
    ledger.claim(rid)
    with ledger.engine.begin() as c:
        c.exec_driver_sql(FORWARD)
    assert ledger.boundary_count() == 1 and before >= 1
    assert ledger.claim(rid)[0] == "replay"


def test_the_forward_script_locks_only_app_users_besides_its_own_tables(ledger):
    with ledger.engine.connect() as c:
        tx = c.begin()
        c.exec_driver_sql(FORWARD)
        modes = own_table_locks(c)
        tx.rollback()
    assert "ShareRowExclusiveLock" in modes.get("app_users", set())
    assert modes["app_users"] <= {"ShareRowExclusiveLock", "AccessShareLock"}
    assert set(modes) <= {"app_users"} | LEDGER_TABLES


def test_the_forward_script_never_blocks_a_commands_account_check(ledger):
    with ledger.engine.connect() as migration, ledger.engine.connect() as command:
        tx = migration.begin()
        migration.exec_driver_sql(FORWARD)                       # holds SHARE ROW EXCLUSIVE on app_users
        command.execute(text("set lock_timeout = '300ms'"))
        command.commit()
        with command.begin():
            assert command.execute(text("select id from app_users where id = :i for share"),
                                   {"i": ledger.acct}).scalar_one() == ledger.acct
        command.execute(text("reset lock_timeout"))
        command.commit()
        tx.rollback()


def test_the_default_rollback_keeps_every_row_and_the_runner_reapplies_it(ledger):
    ledger.set_boundary("now() - interval '1 hour'")
    rid = uuid7()
    ledger.claim(rid)
    rows = ledger.scalar("select count(*) from command_requests")
    boundaries = ledger.boundary_count()
    with ledger.engine.begin() as c:
        guarded_rollback_retain(c, ledger.owned)
    assert ledger.scalar("select count(*) from schema_migrations"
                         " where filename = 'command_request_ledger_migration.sql'") == 0
    assert ledger_present(ledger) and ledger.scalar("select count(*) from command_requests") == rows
    reset_scratch_schema(ledger.url)                             # the runner re-applies the migration
    assert ledger.scalar("select count(*) from schema_migrations"
                         " where filename = 'command_request_ledger_migration.sql'") == 1
    assert ledger.scalar("select count(*) from command_requests") == rows
    assert ledger.boundary_count() == boundaries
    assert ledger.claim(rid)[0] == "replay"


def test_the_destructive_rollback_refuses_while_an_account_check_is_in_flight(ledger):
    holder = ledger.engine.connect()
    tx = holder.begin()
    holder.execute(text("select id from app_users where id = :i for share"), {"i": ledger.other})
    try:
        with ledger.engine.connect() as m:
            m.execute(text("set lock_timeout = '300ms'"))
            m.commit()
            with pytest.raises(Exception) as exc:
                with m.begin():
                    guarded_rollback_drop(m, ledger.owned)
            m.execute(text("reset all"))
            m.commit()
    finally:
        tx.rollback()
        holder.close()
    assert sqlstate(exc.value) == "55P03" and ledger_present(ledger)


def test_the_destructive_rollback_removes_the_ledger_and_reapplication_blocks_old_ids(ledger):
    ledger.set_boundary("now() - interval '1 hour'")
    rid = uuid7()
    ledger.claim(rid)
    with ledger.engine.connect() as c:
        tx = c.begin()
        guarded_rollback_drop(c, ledger.owned)
        modes = own_table_locks(c)
        tx.commit()
    assert not ledger_present(ledger)
    assert "AccessExclusiveLock" in modes.get("app_users", set())
    assert set(modes) <= {"app_users", "schema_migrations"}
    assert ledger.scalar("select count(*) from schema_migrations"
                         " where filename = 'command_request_ledger_migration.sql'") == 0
    reset_scratch_schema(ledger.url)                             # the runner re-applies M-01
    assert ledger_present(ledger)
    with ledger.engine.connect() as c:
        boundaries = c.execute(text("select reason, recorded_by from command_ledger_boundaries")).all()
    assert [tuple(b) for b in boundaries] == [("ledger_created", None)]
    assert ledger.claim_err(rid) == "P4E07"                      # the run before the drop cannot run again
    assert ledger.lookup(rid)[0][0] == "outcome_unknown"
    assert ledger.close(rid)[0][0] == "outcome_unknown"          # never reported as not executed


def test_a_blocked_forward_script_refuses_within_its_budget_and_creates_nothing(ledger):
    with ledger.engine.begin() as c:
        guarded_rollback_drop(c, ledger.owned)
    writer = ledger.engine.connect()
    tx = writer.begin()
    writer.execute(text("update app_users set display_name = display_name where id = :i"), {"i": ledger.other})
    started = time.monotonic()
    try:
        with ledger.engine.connect() as m:
            m.execute(text("set lock_timeout = '300ms'"))
            m.commit()
            with pytest.raises(Exception) as exc:
                with m.begin():
                    m.exec_driver_sql(FORWARD)
            m.execute(text("reset all"))
            m.commit()
    finally:
        elapsed = time.monotonic() - started
        tx.rollback()
        writer.close()
    assert sqlstate(exc.value) == "55P03" and "M-01" in str(exc.value)
    assert 0.3 <= elapsed < 0.6 and not ledger_present(ledger)

