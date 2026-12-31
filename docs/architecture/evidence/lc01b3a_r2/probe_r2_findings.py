"""LC-01B.3A-R2: measure the four findings of the R1 certification at whichever head is checked out.

Prints observations; it asserts nothing about the outcome, so the same file runs before and after the fix.
Run from the repository root under a disposable wrapper, in a runner-provisioned database:

    scripts/certify_expanded_suite.sh --only docs/architecture/evidence/lc01b3a_r2/probe_r2_findings.py -- -s

At the reviewed head (0e4f353) the Docker wrapper stops at P2-01 (that is the finding); P2-02, P3-01 and P3-02
need a cluster whose own port is the published one. P3-02 reads the defective earlier SQL (a99424f) from git.

Uses INBOX_CERTIFICATION_DATABASE_URL as issued by scripts/certify_partitioned.py.
"""
import io
import os
import subprocess
import sys
import threading
import time
from contextlib import redirect_stdout

import pytest
from sqlalchemy import create_engine, event, text

from scripts import run_migrations
from tests.integration.operations_inbox import m01_support as support
from tests.integration.operations_inbox import test_m01_ledger_migration as migration_tests

URL = os.environ.get("INBOX_CERTIFICATION_DATABASE_URL", "")
FILE = "command_request_ledger_migration.sql"


def say(line):
    print(f"PROBE {line}", file=sys.__stdout__, flush=True)      # not the stream the runner's output is redirected to


def one(sql, **params):
    engine = create_engine(URL)
    try:
        with engine.connect() as c:
            return c.execute(text(sql), params).scalar()
    finally:
        engine.dispose()


def test_1_p2_01_target_verification_before_mutation():
    say("server " + one("select current_setting('server_version')"))
    settings = ("select count(*) from pg_db_role_setting s join pg_database d on d.oid = s.setdatabase"
                " where d.datname = current_database()")
    before = one(settings)
    try:
        owned = support.owned_target()
        outcome = f"accepted (published port {owned.port})"
    except support.TargetRefused as exc:
        outcome = f"REFUSED: {exc}"
    say(f"P2-01 server port seen by PostgreSQL: {one('select inet_server_port()')}")
    say(f"P2-01 owned_target(): {outcome}")
    say(f"P2-01 ownership settings committed: before {before}, after {one(settings)}")


@pytest.fixture
def ledger():
    try:
        handle = support.open_ledger(history_from=None)
    except support.TargetRefused:
        pytest.skip("P2-01 refuses this target; use a cluster without port translation")
    yield handle
    handle.cleanup()


def test_2_p2_02_registration_contention_through_the_runner(ledger):
    rid, rows, boundaries = migration_tests.retained_ledger(ledger)
    blocker = ledger.engine.connect()
    tx = blocker.begin()
    blocker.execute(text("lock table schema_migrations in share mode"))    # readers pass, the registration cannot
    out = {}

    def runner():
        started = time.monotonic()
        with redirect_stdout(io.StringIO()) as printed:
            out["code"] = run_migrations.run(URL)
        out["seconds"] = time.monotonic() - started
        out["fail"] = [line for line in printed.getvalue().splitlines() if line.startswith("FAIL")]

    thread = threading.Thread(target=runner)
    thread.start()
    started, blocked, longest = time.monotonic(), 0, 0.0
    while thread.is_alive() and time.monotonic() - started < 34:
        t0 = time.monotonic()
        try:
            with ledger.engine.begin() as w:
                w.execute(text("set local lock_timeout = '2s'"))
                w.execute(text("update app_users set display_name = display_name where id = :i"), {"i": ledger.other})
        except Exception as exc:  # noqa: BLE001
            assert support.sqlstate(exc) == "55P03"
            blocked += 1
        longest = max(longest, time.monotonic() - t0)
        time.sleep(0.1)
    say(f"P2-02 schema_migrations blocked, default lock_timeout: after {time.monotonic() - started:.1f} s the runner is "
        f"{'STILL WAITING' if thread.is_alive() else 'finished'}; account writes refused after waiting 2 s: {blocked}; "
        f"slowest account write {longest:.2f} s")
    if thread.is_alive():
        with ledger.engine.connect() as c:
            say("P2-02 runner waits on: " + str(c.execute(text(
                "select wait_event_type || '/' || wait_event || ' in: ' || left(query, 60) from pg_stat_activity"
                " where datname = current_database() and wait_event_type = 'Lock' and query like 'insert into schema%'"
            )).scalar()))
    tx.rollback()
    blocker.close()
    thread.join(30)
    say(f"P2-02 runner exit {out['code']} after {out['seconds']:.1f} s {out['fail'][:1]}")
    with redirect_stdout(io.StringIO()):
        again = run_migrations.run(URL)
    say(f"P2-02 run after contention cleared: exit {again}; registered {ledger.scalar(migration_tests.REGISTERED)}; rows kept "
        f"{ledger.scalar('select count(*) from command_requests') == rows}; boundaries kept "
        f"{ledger.boundary_count() == boundaries}; replay {ledger.claim(rid)[0]}")


def test_3_p3_01_unrelated_prefixed_backup(ledger):
    schema = "m01_backup_unrelated"
    with ledger.engine.begin() as c:
        c.execute(text(f"create schema {schema}"))
        for table in ledger.LEDGER_TABLES:
            c.execute(text(f"create table {schema}.{table} as select * from {table}"))
        c.execute(text(f"create table {schema}.sentinel (v text)"))
        c.execute(text(f"insert into {schema}.sentinel values ('keep')"))
    try:
        ledger.restore_in_place(schema)
        outcome = "ACCEPTED (restored)"
    except support.TargetRefused as exc:
        outcome = f"refused: {exc}"
    say(f"P3-01 restore of an unrelated m01_backup_ schema: {outcome}")
    say(f"P3-01 unrelated schema and sentinel still exist: {one('select to_regclass(:n) is not null', n=schema + '.sentinel')}")


@pytest.mark.parametrize("sql, delay", [("this head", 0.0), ("this head", 1.3), ("earlier defective", 0.0),
                                        ("earlier defective", 1.3)])
def test_4_p3_02_successful_retry_regression(ledger, monkeypatch, sql, delay):
    """The head's own successful-retry test, run as it is, with the SQL reaching the server `delay` s late."""
    if sql != "this head":
        earlier = subprocess.run(["git", "show", f"a99424f:database/{FILE}"], capture_output=True, text=True, check=True).stdout
        monkeypatch.setattr(migration_tests, "FORWARD", earlier[: earlier.index(support.APPENDIX_MARKER)] + "\n")

    @event.listens_for(ledger.engine, "before_cursor_execute")
    def late(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("-- M-01"):
            time.sleep(delay)

    try:
        migration_tests.test_reapplication_under_the_default_caller_timeout_succeeds_once_contention_clears(ledger)
        outcome = "PASSES"
    except Exception as exc:  # noqa: BLE001 - any failure of the regression is an observation here
        outcome = f"fails ({type(exc).__name__}): " + str(exc).splitlines()[0][:110]
    say(f"P3-02 successful-retry test, {sql} SQL, dispatched {delay} s late: {outcome}")
