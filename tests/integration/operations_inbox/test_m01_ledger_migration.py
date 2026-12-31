"""M-01 (LC-01B.3A): migration safety on disposable PostgreSQL.

Exercises the committed migration file and the rollback scripts committed
(commented) at its end, which tests/test_m01_record_sync.py keeps identical to
the certified canonical record:

- the runner applies M-01 right after M-02 and records it once;
- re-running the forward script changes nothing (no second first boundary);
- the forward script locks only app_users and schema_migrations (SHARE ROW
  EXCLUSIVE) besides its own tables, never blocks a command's account check, and when an account writer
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
  boundary, and succeeds once the contention clears;
- the runner's own registration in schema_migrations is covered too
  (LC-01B.3A-R2): run through scripts/run_migrations.py, contention on that
  table refuses the same way, before anything is held, and any other lock
  wait up to the commit is bounded (the caller's lock_timeout, or 30 s);
- a test that releases a blocker first requires positive evidence that the
  migration's own backend met it (refused_attempt_observed), so SQL that is
  dispatched late can never pass for a successful retry.

The destructive rollback (LC-01B.3A-R3) takes schema_migrations and M-01's
row in its same all-or-nothing NOWAIT attempt: blocked there, it refuses
within its budget holding nothing between attempts, keeps the ledger, its
history and the registration, and succeeds once the contention clears.

Every test runs in a database this process exclusively owns (m01_support);
the destructive rollback runs only through its ownership-checked helper.
"""
from __future__ import annotations

import io
import os
import threading
import time
from contextlib import redirect_stdout

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from scripts import run_migrations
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


def test_the_forward_script_locks_only_app_users_and_the_registration_besides_its_own_tables(ledger):
    with ledger.engine.connect() as c:
        tx = c.begin()
        c.exec_driver_sql(FORWARD)
        modes = own_table_locks(c)
        tx.rollback()
    assert "ShareRowExclusiveLock" in modes.get("app_users", set())
    assert modes["app_users"] <= {"ShareRowExclusiveLock", "AccessShareLock"}
    assert modes["schema_migrations"] == {"ShareRowExclusiveLock"}       # its readers are never blocked
    assert set(modes) <= {"app_users", "schema_migrations"} | LEDGER_TABLES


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


def backend_pid(conn):
    return conn.execute(text("select pg_backend_pid()")).scalar_one()


def forward_in_background(ledger, caller_timeout=None, sql=None, dispatch_delay=0.0):
    """Run the forward script in its own session and transaction; return (thread, out) once its session is open,
    which says nothing about the script having reached the server (dispatch_delay makes that explicit).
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
            time.sleep(dispatch_delay)
            t0 = time.monotonic()
            try:
                m.exec_driver_sql(sql or FORWARD)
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


def runner_in_background(ledger, caller_timeout=None):
    """The actual migration runner (scripts/run_migrations.py) against the owned database, in a thread. out records
    its backend pid, exit code (state), output (message) and seconds. A caller's lock_timeout is the session's."""
    name = f"m01_runner_{uuid7().hex[-12:]}"
    url = make_url(ledger.url).update_query_dict({"application_name": name})
    if caller_timeout:
        url = url.update_query_dict({"options": f"-c lock_timeout={caller_timeout}"})
    out: dict = {"lock_waits": 0}

    def run():
        t0 = time.monotonic()
        with redirect_stdout(io.StringIO()) as printed:
            out["state"] = run_migrations.run(url.render_as_string(hide_password=False))
        out["seconds"], out["message"] = time.monotonic() - t0, printed.getvalue()

    thread = threading.Thread(target=run)
    thread.start()
    deadline = time.monotonic() + 10
    while "pid" not in out and time.monotonic() < deadline:
        with ledger.engine.connect() as c:
            pid = c.execute(text("select pid from pg_stat_activity where application_name = :n"
                                 " and datname = current_database()"), {"n": name}).scalar()
        if pid is not None:
            out["pid"] = pid
    assert "pid" in out, "the runner never connected"
    return thread, out


CONTENDED = "('app_users', 'schema_migrations', 'command_requests', 'command_ledger_boundaries', 'command_request_resolutions')"


def refused_attempt_observed(ledger, thread, out, blocker_pid, timeout=10.0, script="-- M-01:%") -> bool:
    """Positive evidence, from the server, that the migration's own backend met the blocker: in this database,
    backend out["pid"] is executing the M-01 script and is in its back-off sleep, which it reaches only after a
    refused attempt; it holds none of the tables; and the blocker still holds one of them. The caller keeps the
    blocker's transaction open from before the script is sent until this returns, and starts no other writer
    before, so the refused attempt can only have met the blocker. False if the script queues for a lock instead,
    ends, or shows no such evidence in time (for example because it has not reached the server yet)."""
    deadline = time.monotonic() + timeout
    while thread.is_alive() and time.monotonic() < deadline:
        with ledger.engine.connect() as c:
            wait, holds, blocked = c.execute(text(
                "with held as (select l.pid from pg_locks l join pg_class t on t.oid = l.relation"
                "  where l.granted and l.database = (select oid from pg_database where datname = current_database())"
                f"  and t.relname in {CONTENDED})"
                " select (select wait_event_type || '/' || wait_event from pg_stat_activity where pid = :m"
                "          and datname = current_database() and state = 'active' and query like :q),"
                "        exists (select 1 from held where pid = :m), exists (select 1 from held where pid = :b)"),
                {"m": out["pid"], "b": blocker_pid, "q": script}).one()
        if wait and wait.startswith("Lock/"):
            return False
        if wait == "Timeout/PgSleep" and not holds and blocked:
            return True
        time.sleep(0.005)
    return False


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
    assert modes["schema_migrations"] == {"ShareRowExclusiveLock"}
    assert set(modes) <= {"app_users", "schema_migrations"} | LEDGER_TABLES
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
        contended = refused_attempt_observed(ledger, thread, out, backend_pid(conn))
        writer_waits = watch(ledger, thread, out, 1.0) if contended else []     # holding nothing in between
        still_retrying = thread.is_alive()
    finally:
        tx.rollback()
        conn.close()
    thread.join(10)
    assert contended, "the migration never met the reader: this run proves nothing about a retry"
    assert still_retrying and writer_waits and max(writer_waits) < 0.5
    assert out["state"] == "applied" and out["seconds"] < 5 and out["lock_waits"] == 0, out
    assert ledger.scalar("select count(*) from command_requests") == rows
    assert ledger.boundary_count() == boundaries and ledger.claim(rid)[0] == "replay"


def test_sql_dispatched_late_is_not_mistaken_for_contention(ledger):
    """P3-02: with the script still on its way there is no evidence; it appears only once the script has run into
    the reader, however late that is."""
    retained_ledger(ledger)
    conn, tx = hold(ledger, "reader", uuid7())
    try:
        thread, out = forward_in_background(ledger, dispatch_delay=1.5)
        before_dispatch = refused_attempt_observed(ledger, thread, out, backend_pid(conn), timeout=1.0)
        after_dispatch = refused_attempt_observed(ledger, thread, out, backend_pid(conn))
    finally:
        tx.rollback()
        conn.close()
    thread.join(10)
    assert (before_dispatch, after_dispatch) == (False, True) and out["state"] == "applied", out


@pytest.mark.parametrize("dispatch_delay", [0.0, 1.3])
def test_a_script_that_queues_for_the_retained_ledger_gives_no_evidence(ledger, dispatch_delay):
    """P3-02: the defect R1 closed (a wait for the ledger while holding app_users), re-created by removing the
    up-front ledger lock. The successful-retry test must fail on it at any dispatch time."""
    retained_ledger(ledger)
    up_front = "execute 'lock table ' || retained || ' in access exclusive mode nowait';"
    assert FORWARD.count(up_front) == 1
    conn, tx = hold(ledger, "reader", uuid7())
    try:
        thread, out = forward_in_background(ledger, sql=FORWARD.replace(up_front, "null;"),
                                            dispatch_delay=dispatch_delay)
        contended = refused_attempt_observed(ledger, thread, out, backend_pid(conn))
        queued = ledger.wait_for_lock(out["pid"])
    finally:
        tx.rollback()
        conn.close()
    thread.join(10)
    assert not contended and queued


# ------------------------------------------------------------------ the runner's registration (R2, P2-02)
def block_registration(ledger, how):
    """An open transaction in the way of the runner's insert into schema_migrations; its reads pass."""
    conn = ledger.engine.connect()
    tx = conn.begin()
    conn.execute(text({
        "table lock": "lock table schema_migrations in share mode",
        "uncommitted registration": "insert into schema_migrations (filename)"
                                    " values ('command_request_ledger_migration.sql')",
        "sequence": "alter sequence schema_migrations_id_seq cache 1",
    }[how]))
    return conn, tx


def ledger_state(ledger):
    with ledger.engine.connect() as c:
        return (tuple(c.execute(text(LEDGER_DEFINITION)).one()),
                [tuple(r) for r in c.execute(text("select * from command_requests order by id"))],
                [tuple(r) for r in c.execute(text("select * from command_ledger_boundaries order by id"))])


def assert_the_runner_reapplies(ledger, rid, state):
    with redirect_stdout(io.StringIO()):
        assert run_migrations.run(ledger.url) == 0
    assert ledger.scalar(REGISTERED) == 1
    assert ledger_state(ledger)[1:] == state[1:]             # rows with their outcomes, boundary identities
    assert ledger.claim(rid)[0] == "replay"


@pytest.mark.parametrize("how, caller_timeout, budget", [
    ("table lock", "500ms", 0.5), ("uncommitted registration", "500ms", 0.5), ("table lock", None, 30.0)])
def test_the_runner_refuses_within_its_budget_while_its_registration_is_blocked(ledger, how, caller_timeout, budget):
    rid, _, _ = retained_ledger(ledger)
    state = ledger_state(ledger)
    conn, tx = block_registration(ledger, how)
    try:
        thread, out = runner_in_background(ledger, caller_timeout)
        writer_waits = watch(ledger, thread, out, budget + 10)
        thread.join(10)
    finally:
        tx.rollback()
        conn.close()
    assert out["state"] == 1 and "FAIL  command_request_ledger_migration.sql" in out["message"], out
    assert "schema_migrations were not available" in out["message"], out
    assert budget <= out["seconds"] < budget + 3, out
    assert out["lock_waits"] == 0, "the runner queued for a lock"
    assert writer_waits and max(writer_waits) < 0.5, writer_waits        # account writes were never blocked
    assert ledger_state(ledger) == state and ledger.scalar(REGISTERED) == 0
    assert_the_runner_reapplies(ledger, rid, state)


def test_the_runner_succeeds_once_its_registration_is_free(ledger):
    rid, _, _ = retained_ledger(ledger)
    state = ledger_state(ledger)
    conn, tx = block_registration(ledger, "table lock")
    try:
        thread, out = runner_in_background(ledger)
        contended = refused_attempt_observed(ledger, thread, out, backend_pid(conn))
        writer_waits = watch(ledger, thread, out, 1.0) if contended else []
    finally:
        tx.rollback()
        conn.close()
    thread.join(10)
    assert contended and max(writer_waits) < 0.5
    assert out["state"] == 0 and out["lock_waits"] == 0 and ledger.scalar(REGISTERED) == 1, out
    assert ledger_state(ledger)[1:] == state[1:] and ledger.claim(rid)[0] == "replay"


def test_a_fresh_installation_blocked_at_its_registration_creates_nothing(ledger):
    with ledger.engine.begin() as c:
        guarded_rollback_drop(c, ledger.owned)
    conn, tx = block_registration(ledger, "table lock")
    try:
        thread, out = runner_in_background(ledger, "500ms")
        thread.join(10)
    finally:
        tx.rollback()
        conn.close()
    assert out["state"] == 1 and "schema_migrations were not available" in out["message"], out
    assert not ledger_present(ledger) and ledger.scalar(REGISTERED) == 0
    with redirect_stdout(io.StringIO()):
        assert run_migrations.run(ledger.url) == 0
    assert ledger_present(ledger) and ledger.scalar(REGISTERED) == 1 and ledger.boundary_count() == 1


@pytest.mark.parametrize("caller_timeout, bound", [("500ms", 0.5), (None, 30.0)])
def test_any_other_wait_of_the_registration_is_bounded_and_rolls_everything_back(ledger, caller_timeout, bound):
    """The backstop: the insert waits for something no table lock covers (its id sequence), with app_users held.
    An account write waits behind it, for no longer than the bound, and then goes through."""
    rid, _, _ = retained_ledger(ledger)
    state = ledger_state(ledger)
    conn, tx = block_registration(ledger, "sequence")
    try:
        thread, out = runner_in_background(ledger, caller_timeout)
        waited = ledger.wait_for_lock(out["pid"])
        t0 = time.monotonic()
        with ledger.engine.begin() as w:
            w.execute(text(f"set local lock_timeout = '{int(bound) + 5}s'"))     # fails, never hangs, without the bound
            w.execute(text("update app_users set display_name = display_name where id = :i"), {"i": ledger.other})
        account_write = time.monotonic() - t0
        thread.join(10)
        released_by_the_bound = tx.is_active                 # the blocker is still there: the timeout ended it
    finally:
        tx.rollback()
        conn.close()
    assert waited and released_by_the_bound and account_write < bound + 1, (out, account_write)
    assert out["state"] == 1 and "lock timeout" in out["message"], out
    assert bound <= out["seconds"] < bound + 3, out
    assert ledger_state(ledger) == state and ledger.scalar(REGISTERED) == 0
    assert_the_runner_reapplies(ledger, rid, state)


@pytest.mark.parametrize("caller, during", [(None, "30s"), ("0", "30s"), ("700ms", "700ms"), ("2min", "2min")])
def test_the_callers_lock_timeout_is_kept(ledger, caller, during):
    """A caller's own lock_timeout stays in force; the 30 s default is set only without one, only for the
    migration's transaction, and is gone after a commit and after a rollback."""
    with ledger.engine.connect() as c:
        def setting():
            return c.execute(text("select current_setting('lock_timeout')")).scalar_one()
        if caller:
            c.execute(text(f"set lock_timeout = '{caller}'"))
        before = setting()
        c.commit()
        for finish in ("commit", "rollback"):
            tx = c.begin()
            c.exec_driver_sql(FORWARD)
            assert setting() == during
            getattr(tx, finish)()
            assert setting() == before
            c.commit()
        c.execute(text("reset lock_timeout"))
        c.commit()


# ------------------------------------------------------------- the destructive rollback's deregistration (R3, P2-03)
# Within the first 1024 characters, which is all pg_stat_activity keeps by default (track_activity_query_size).
ROLLBACK_SCRIPT = "%lock table app_users, command_requests, command_request_resolutions, command_ledger_boundaries%"
DEREGISTRATION_BLOCKERS = {
    "table lock": "lock table schema_migrations in share mode",
    "uncommitted change to the row": "update schema_migrations set filename = filename where filename = '{file}'",
    "row lock": "select 1 from schema_migrations where filename = '{file}' for update",
}


def block_deregistration(ledger, how):
    conn = ledger.engine.connect()
    tx = conn.begin()
    conn.execute(text(DEREGISTRATION_BLOCKERS[how].format(file="command_request_ledger_migration.sql")))
    return conn, tx, backend_pid(conn)


def rollback_in_background(ledger, caller_timeout=None):
    """The destructive rollback through its ownership-checked helper, in its own session and transaction."""
    out: dict = {"lock_waits": 0}
    started = threading.Event()

    def run():
        with ledger.engine.connect() as m:
            out["pid"] = backend_pid(m)
            m.commit()
            tx = m.begin()
            if caller_timeout:
                m.execute(text(f"set local lock_timeout = '{caller_timeout}'"))
            started.set()
            t0 = time.monotonic()
            try:
                guarded_rollback_drop(m, ledger.owned)
                out["during"] = m.execute(text("select current_setting('lock_timeout')")).scalar_one()
                tx.commit()
                out["state"] = "rolled back"
            except Exception as exc:  # noqa: BLE001
                tx.rollback()
                out["state"], out["message"] = sqlstate(exc), str(getattr(exc, "orig", exc))
            out["seconds"] = time.monotonic() - t0

    thread = threading.Thread(target=run)
    thread.start()
    started.wait(10)
    return thread, out


@pytest.mark.parametrize("how, caller_timeout, budget", [
    ("table lock", "500ms", 0.5), ("uncommitted change to the row", "500ms", 0.5), ("row lock", "500ms", 0.5),
    ("table lock", None, 30.0), ("row lock", None, 30.0)])
def test_the_destructive_rollback_refuses_within_its_budget_while_its_deregistration_is_blocked(
        ledger, how, caller_timeout, budget):
    rid, _, _ = retained_ledger(ledger)
    assert_the_runner_reapplies(ledger, rid, ledger_state(ledger))             # registered again, then the drop
    state, triggers = ledger_state(ledger), ledger.trigger_state()
    blocker, tx, blocker_pid = block_deregistration(ledger, how)
    try:
        thread, out = rollback_in_background(ledger, caller_timeout)
        assert refused_attempt_observed(ledger, thread, out, blocker_pid, script=ROLLBACK_SCRIPT), \
            "no server-side evidence that the rollback met the blocker"
        writer_waits = watch(ledger, thread, out, budget + 10)
        thread.join(10)
    finally:
        tx.rollback()
        blocker.close()
    assert out["state"] == "55P03" and "M-01 rollback" in out["message"] and "schema_migrations" in out["message"], out
    assert budget <= out["seconds"] < budget + (1.0 if budget < 1 else 3.0), out
    assert out["lock_waits"] == 0, "the rollback queued for a lock"
    assert writer_waits and max(writer_waits) < 0.5, writer_waits                # app_users held only within attempts
    assert ledger_state(ledger) == state and ledger.trigger_state() == triggers  # history, identities, triggers
    assert ledger.scalar(REGISTERED) == 1                                        # and the registration kept
    # Contention cleared: the same rollback succeeds, and the runner re-applies M-01 (A13).
    thread, out = rollback_in_background(ledger, caller_timeout)
    thread.join(60)
    assert out["state"] == "rolled back" and not ledger_present(ledger) and ledger.scalar(REGISTERED) == 0, out
    with redirect_stdout(io.StringIO()):
        assert run_migrations.run(ledger.url) == 0
    assert ledger.scalar(REGISTERED) == 1 and ledger.boundary_count() == 1
    assert ledger.claim_err(rid) == "P4E07"                                      # pre-drop ids stay blocked


@pytest.mark.parametrize("caller, during", [(None, "30s"), ("700ms", "700ms"), ("2min", "2min")])
def test_the_destructive_rollback_keeps_the_callers_lock_timeout(ledger, caller, during):
    thread, out = rollback_in_background(ledger, caller)
    thread.join(60)
    assert out["state"] == "rolled back" and out["during"] == during, out
    with ledger.engine.connect() as c:
        assert c.execute(text("select current_setting('lock_timeout')")).scalar_one() == "0"
