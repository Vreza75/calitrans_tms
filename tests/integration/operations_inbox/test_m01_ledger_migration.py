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
  drop can never run again or be reported as not executed;
- re-applied over a retained ledger (LC-01B.3A-R1), it takes every lock it
  needs up front, all-or-nothing and NOWAIT: while ledger readers or writers
  are active it never queues and never blocks an account writer between
  attempts, refuses within its budget (the caller's lock_timeout, or 30 s by
  default) with no registration and no schema change, keeps every row and
  boundary, and succeeds once the contention clears.

Every test runs in a database this process exclusively owns (m01_support);
the destructive rollback runs only through its ownership-checked helper.
"""
from __future__ import annotations

import os
import threading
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


# ------------------------------------------------------------------ reapplication over a retained ledger (R1, P2-03)
REGISTERED = "select count(*) from schema_migrations where filename = 'command_request_ledger_migration.sql'"
LEDGER_DEFINITION = (
    "select (select array_agg(t.oid::bigint order by t.oid) from pg_trigger t join pg_class c on c.oid = t.tgrelid"
    "  where c.relname in ('command_requests', 'command_ledger_boundaries', 'command_request_resolutions')"
    "  and not t.tgisinternal),"
    " (select array_agg(p.xmin::text order by p.oid) from pg_proc p where p.proname like 'command\\_%')")


def retained_ledger(ledger):
    """A ledger with a committed row and an extra boundary, then the default rollback (deregister only)."""
    rid = uuid7()
    ledger.set_boundary("now() - interval '1 hour'")
    ledger.claim(rid)
    with ledger.engine.begin() as c:
        guarded_rollback_retain(c, ledger.owned)
    return rid, ledger.scalar("select count(*) from command_requests"), ledger.boundary_count()


def hold(ledger, kind, rid):
    """An active retained-ledger reader (an open transaction that read it) or writer (an uncommitted claim)."""
    if kind == "writer":
        return ledger.open_original(rid)
    conn = ledger.engine.connect()
    tx = conn.begin()
    conn.execute(text("select count(*) from command_requests"))
    return conn, tx


def forward_in_background(ledger, caller_timeout=None):
    """Run the forward script in its own session and transaction; return (thread, out) once it has started.
    out records its pid, outcome, SQLSTATE, message, seconds, and whether it was ever seen in a lock wait."""
    out: dict = {"lock_waits": 0}
    started = threading.Event()

    def run():
        with ledger.engine.connect() as m:
            out["pid"] = m.execute(text("select pg_backend_pid()")).scalar_one()
            m.commit()
            tx = m.begin()
            if caller_timeout:
                m.execute(text(f"set local lock_timeout = '{caller_timeout}'"))
            started.set()
            t0 = time.monotonic()
            try:
                m.exec_driver_sql(FORWARD)
                tx.commit()
                out["state"] = "applied"
            except Exception as exc:  # noqa: BLE001
                tx.rollback()
                out["state"], out["message"] = sqlstate(exc), str(getattr(exc, "orig", exc))
            out["seconds"] = time.monotonic() - t0

    thread = threading.Thread(target=run)
    thread.start()
    started.wait(10)
    return thread, out


def watch(ledger, thread, out, seconds):
    """For `seconds` (or until the script ends), count observations of it waiting on a lock, and check that an
    account writer is never blocked by it: it must hold nothing between attempts."""
    deadline = time.monotonic() + seconds
    writer_waits = []
    while thread.is_alive() and time.monotonic() < deadline:
        out["lock_waits"] += ledger.scalar(
            "select count(*) from pg_stat_activity where pid = :p and datname = current_database()"
            " and wait_event_type = 'Lock'", p=out["pid"])
        with ledger.engine.connect() as w:
            w.execute(text("set lock_timeout = '1s'"))
            w.commit()
            t0 = time.monotonic()
            with w.begin():
                w.execute(text("update app_users set display_name = display_name where id = :i"), {"i": ledger.other})
            writer_waits.append(time.monotonic() - t0)
            w.execute(text("reset lock_timeout"))
            w.commit()
        time.sleep(0.02)
    return writer_waits


def test_reapplication_over_a_retained_ledger_takes_every_lock_up_front(ledger):
    retained_ledger(ledger)
    with ledger.engine.connect() as c:
        tx = c.begin()
        c.exec_driver_sql(FORWARD)
        modes = own_table_locks(c)
        tx.rollback()
    assert modes["app_users"] <= {"ShareRowExclusiveLock", "AccessShareLock"}
    assert set(modes) <= {"app_users"} | LEDGER_TABLES
    for table in LEDGER_TABLES:                     # the strongest lock any later statement needs, taken first
        assert "AccessExclusiveLock" in modes[table], (table, modes[table])


@pytest.mark.parametrize("kind", ["reader", "writer"])
def test_reapplication_refuses_within_its_budget_while_the_retained_ledger_is_in_use(ledger, kind):
    rid, rows, boundaries = retained_ledger(ledger)
    with ledger.engine.connect() as c:
        definition = tuple(c.execute(text(LEDGER_DEFINITION)).one())
    conn, tx = hold(ledger, kind, uuid7())
    try:
        thread, out = forward_in_background(ledger, caller_timeout="500ms")
        writer_waits = watch(ledger, thread, out, 10)
        thread.join(10)
    finally:
        tx.rollback()
        conn.close()
    assert out["state"] == "55P03" and "M-01" in out["message"] and "retained ledger" in out["message"], out
    assert 0.5 <= out["seconds"] < 1.5, out
    assert out["lock_waits"] == 0, "the script queued for a lock"
    assert writer_waits and max(writer_waits) < 0.5, writer_waits   # it held app_users only within attempts
    with ledger.engine.connect() as c:
        assert tuple(c.execute(text(LEDGER_DEFINITION)).one()) == definition   # no schema change
    assert ledger.scalar(REGISTERED) == 0                                      # no registration
    assert ledger.scalar("select count(*) from command_requests") == rows
    assert ledger.boundary_count() == boundaries
    reset_scratch_schema(ledger.url)                                           # contention cleared: the runner
    assert ledger.scalar(REGISTERED) == 1                                      # re-applies it
    assert ledger.scalar("select count(*) from command_requests") == rows
    assert ledger.boundary_count() == boundaries and ledger.claim(rid)[0] == "replay"


def test_reapplication_under_the_default_caller_timeout_refuses_at_30_seconds(ledger):
    retained_ledger(ledger)
    conn, tx = hold(ledger, "writer", uuid7())
    try:
        thread, out = forward_in_background(ledger)          # lock_timeout 0: the documented 30 s budget
        writer_waits = watch(ledger, thread, out, 40)
        thread.join(10)
    finally:
        tx.rollback()
        conn.close()
    assert out["state"] == "55P03" and "M-01" in out["message"] and "00:00:30" in out["message"], out
    assert 29.5 <= out["seconds"] < 33, out
    assert out["lock_waits"] == 0 and max(writer_waits) < 0.5
    assert ledger.scalar(REGISTERED) == 0


def test_reapplication_under_the_default_caller_timeout_succeeds_once_contention_clears(ledger):
    rid, rows, boundaries = retained_ledger(ledger)
    conn, tx = hold(ledger, "reader", uuid7())
    try:
        thread, out = forward_in_background(ledger)
        watch(ledger, thread, out, 1.0)                      # retrying, holding nothing in between
        assert thread.is_alive()
    finally:
        tx.rollback()
        conn.close()
    thread.join(10)
    assert out["state"] == "applied" and out["seconds"] < 5 and out["lock_waits"] == 0, out
    assert ledger.scalar("select count(*) from command_requests") == rows
    assert ledger.boundary_count() == boundaries and ledger.claim(rid)[0] == "replay"
