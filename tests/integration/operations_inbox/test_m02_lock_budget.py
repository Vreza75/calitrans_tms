"""LC-01B.2-R4-TIMEOUT-CLOSURE: the M-02 lock-acquisition budget.

The forward migration and its rollback take order_intake_drafts,
order_intake and loads all or nothing (NOWAIT, retried holding none). One
elapsed-time budget - lock_timeout, else 30 s, counted from the start of
the migration's transaction - covers every attempt. It is checked before
every attempt (so before every retry), after every attempt whether it
succeeded or failed, and every retry sleep is cut to what remains. Past
it: SQLSTATE 55P03, the transaction rolls back, and no lock, schema
change or floor change survives.

Disposable PostgreSQL, synthetic data. Schedules are driven by observing
the migration session (pg_stat_activity), not by guessing its timing. At
the reviewed head 1de3e0b, T1 (both directions) and T5 fail.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox.test_lc01b2_concurrency import env  # noqa: F401 (fixture)
from tests.integration.operations_inbox.test_m02_row_revision_migration import rollback_statements

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

MIGRATION = Path(__file__).resolve().parents[3] / "database" / "row_revision_migration.sql"
TABLES = ("order_intake_drafts", "order_intake", "loads")


def _forward(conn):
    conn.exec_driver_sql(MIGRATION.read_text(encoding="utf-8"))


def _rollback(conn):
    for statement in rollback_statements():
        conn.execute(text(statement))


DIRECTIONS = {"forward": _forward, "rollback": _rollback}


def _sqlstate(exc):
    while exc is not None:
        code = getattr(exc, "pgcode", None) or getattr(getattr(exc, "orig", None), "pgcode", None)
        if code:
            return code
        exc = exc.__cause__ or exc.__context__
    return None


def _state(engine):
    """What a refused attempt must leave untouched."""
    with engine.connect() as conn:
        return {
            "columns": conn.execute(text(
                "select table_name from information_schema.columns where column_name = 'row_revision'"
                " and table_name in ('loads', 'order_intake', 'order_intake_drafts') order by 1")).scalars().all(),
            "triggers": conn.execute(text(
                "select tgname from pg_trigger where tgname in ('trg_loads_row_revision',"
                " 'trg_order_intake_row_revision', 'trg_order_intake_drafts_row_revision') order by 1")).scalars().all(),
            "floor": conn.execute(text("select floor_revision from row_revision_floor")).scalar_one_or_none(),
            "recorded": conn.execute(text(
                "select count(*) from schema_migrations where filename = 'row_revision_migration.sql'")).scalar_one(),
        }


def _locks_held_by(engine, pid):
    with engine.connect() as conn:
        return conn.execute(text(
            "select c.relname, l.mode from pg_locks l join pg_class c on c.oid = l.relation"
            " where l.pid = :p and c.relname in ('loads', 'order_intake', 'order_intake_drafts')"
        ), {"p": pid}).all()


class Attempt(threading.Thread):
    """One migration attempt in its own transaction with the given budget.
    Records the outcome, the session pid, and how long the transaction ran."""

    def __init__(self, engine, direction, budget, *, before=None, name="m02_budget"):
        super().__init__(daemon=True)
        self.engine, self.work, self.budget, self.before, self.name = engine, DIRECTIONS[direction], budget, before, name
        self.error = None
        self.pid = None
        self.elapsed = None

    def run(self):
        with self.engine.connect() as conn:
            conn.execute(text("reset all"))  # whatever an earlier user of this pooled connection set
            conn.execute(text(f"set application_name = '{self.name}'"))
            conn.execute(text(f"set lock_timeout = '{self.budget}'"))
            self.pid = conn.execute(text("select pg_backend_pid()")).scalar_one()
            conn.commit()
            started = time.monotonic()
            try:
                with conn.begin():
                    if self.before:
                        conn.execute(text(self.before))
                    self.work(conn)
            except BaseException as exc:  # recorded and asserted by the test
                self.error = exc
            self.elapsed = time.monotonic() - started
            # Pooled connection: do not hand a short lock_timeout to the next test.
            conn.execute(text("reset all"))
            conn.commit()


def _sample_backoff(engine, attempt, *, until_first=False, timeout=30.0):
    """Sample the attempt's session until it ends (or, with until_first,
    until it is first seen backing off). Returns (samples taken while it
    was in its retry sleep, locks on the three tables it held at those
    moments). A NOWAIT attempt takes microseconds, so between attempts the
    session reads as continuously sleeping."""
    sleeping_samples, held = 0, []
    deadline = time.monotonic() + timeout
    with engine.connect() as conn:
        while attempt.pid is None and attempt.is_alive() and time.monotonic() < deadline:
            time.sleep(0.001)
        while time.monotonic() < deadline and attempt.is_alive():
            # By pid: pooled idle sessions keep earlier attempts' application_name.
            row = conn.execute(text(
                "select a.wait_event, (select count(*) from pg_locks l join pg_class c on c.oid = l.relation"
                " where l.pid = a.pid and c.relname in ('loads', 'order_intake', 'order_intake_drafts'))"
                " from pg_stat_activity a where a.pid = :p"), {"p": attempt.pid}).first()
            conn.rollback()
            if row and row[0] == "PgSleep":
                sleeping_samples += 1
                held.append(row[1])
                if until_first:
                    break
            time.sleep(0.002)
    return sleeping_samples, [count for count in held if count]


class Blocker:
    """An open reader on order_intake: makes every NOWAIT attempt fail until
    released (ACCESS SHARE conflicts with ACCESS EXCLUSIVE)."""

    def __init__(self, engine):
        self.conn = engine.connect()
        self.tx = self.conn.begin()
        self.conn.execute(text("select count(*) from order_intake"))

    def release(self):
        if self.tx.is_active:
            self.tx.rollback()
        self.conn.close()


def _prepare(env, direction):
    if direction == "forward":  # start from the pre-M-02 state, as the runner would
        with env["engine"].begin() as conn:
            _rollback(conn)
    return _state(env["engine"])


def _assert_refused_cleanly(env, attempt, before):
    assert _sqlstate(attempt.error) == "55P03", attempt.error
    assert "M-02" in str(attempt.error) and "nothing was changed" in str(attempt.error)
    assert _locks_held_by(env["engine"], attempt.pid) == []
    assert _state(env["engine"]) == before


@pytest.mark.parametrize("direction", ["forward", "rollback"])
def test_t1_blocker_released_after_the_deadline_before_the_next_retry_is_refused(env, direction):
    """The reported defect: 20 ms budget; the blocker goes away while the
    script backs off, after which a retry past the deadline must not win."""
    before = _prepare(env, direction)
    blocker = Blocker(env["engine"])
    attempt = Attempt(env["engine"], direction, "20ms")
    try:
        attempt.start()
        samples, _ = _sample_backoff(env["engine"], attempt, until_first=True)
        assert samples == 1, ("never seen backing off", attempt.error)
    finally:
        blocker.release()  # released during the first back-off
    attempt.join(30)
    assert not attempt.is_alive()
    assert attempt.error is not None, f"acquired after {attempt.elapsed * 1000:.0f} ms against a 20 ms budget"
    _assert_refused_cleanly(env, attempt, before)
    assert attempt.elapsed < 0.020 + 0.040  # the back-off was cut to the remaining budget


@pytest.mark.parametrize("direction", ["forward", "rollback"])
def test_t2_blocker_released_before_the_deadline_is_acquired(env, direction):
    before = _prepare(env, direction)
    blocker = Blocker(env["engine"])
    attempt = Attempt(env["engine"], direction, "5s")
    try:
        attempt.start()
        samples, _ = _sample_backoff(env["engine"], attempt, until_first=True)
        assert samples == 1, ("never seen backing off", attempt.error)
    finally:
        blocker.release()
    attempt.join(30)
    assert attempt.error is None, attempt.error
    assert attempt.elapsed < 5
    after = _state(env["engine"])
    expected = (["loads", "order_intake", "order_intake_drafts"] if direction == "forward" else [])
    assert after["columns"] == expected and after != before


@pytest.mark.parametrize("direction", ["forward", "rollback"])
def test_t3_blocker_held_past_the_deadline_is_refused_within_the_budget(env, direction):
    before = _prepare(env, direction)
    blocker = Blocker(env["engine"])
    attempt = Attempt(env["engine"], direction, "400ms")
    try:
        attempt.start()
        attempt.join(30)
    finally:
        blocker.release()  # only after the attempt has ended
    _assert_refused_cleanly(env, attempt, before)
    assert 0.400 <= attempt.elapsed < 0.400 + 0.100, attempt.elapsed


@pytest.mark.parametrize("direction", ["forward", "rollback"])
def test_t4_repeated_failed_nowait_attempts_back_off_holding_nothing(env, direction):
    before = _prepare(env, direction)
    blocker = Blocker(env["engine"])
    attempt = Attempt(env["engine"], direction, "600ms")
    try:
        attempt.start()
        samples, held_while_sleeping = _sample_backoff(env["engine"], attempt)
        attempt.join(30)
    finally:
        blocker.release()
    _assert_refused_cleanly(env, attempt, before)
    # Each back-off is at most 50 ms, so a 600 ms refusal took at least 12
    # failed NOWAIT attempts; the session held none of the three tables at
    # any sampled moment between them.
    assert 0.600 <= attempt.elapsed < 0.700, attempt.elapsed
    assert samples >= 20, samples
    assert held_while_sleeping == [], held_while_sleeping


@pytest.mark.parametrize("direction", ["forward", "rollback"])
def test_t5_budget_already_spent_in_the_transaction_refuses_before_any_attempt(env, direction):
    """Checked before every attempt, the first included: the budget counts
    from the start of the migration's transaction."""
    before = _prepare(env, direction)
    attempt = Attempt(env["engine"], direction, "20ms", before="select pg_sleep(0.1)")
    attempt.start()
    attempt.join(30)
    assert attempt.error is not None, "acquired although its 20 ms budget was already spent"
    _assert_refused_cleanly(env, attempt, before)


def test_t6_ordinary_writes_unaffected_after_a_refusal(env):
    before = _prepare(env, "rollback")
    blocker = Blocker(env["engine"])
    attempt = Attempt(env["engine"], "rollback", "100ms")
    try:
        attempt.start()
        attempt.join(30)
    finally:
        blocker.release()
    _assert_refused_cleanly(env, attempt, before)
    with env["engine"].begin() as conn:
        conn.execute(text("set local lock_timeout = '1s'"))
        old, new = conn.execute(text(
            "with o as (select row_revision from loads order by id limit 1)"
            " update loads set status = status where id = (select id from loads order by id limit 1)"
            " returning (select row_revision from o), row_revision")).one()
    assert new == old + 1
