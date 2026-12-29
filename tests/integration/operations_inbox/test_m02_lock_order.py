"""LC-01B.2-R3-DEADLOCK-CLOSURE: M-02 migration locking against business
commands. Disposable PostgreSQL, synthetic data.

Business transactions do not share one table order:
  link / update-load   order_intake (row) -> loads (ACCESS SHARE) -> customers -> loads (row)
  movement approval    order_intake_drafts -> order_intake -> loads
  movement trigger     loads (INSERT/UPDATE) -> order_intake (row, inside the trigger)
  reads and joins      ACCESS SHARE on each table, in planner order
So a migration that *waits* for one of the three tables while holding
another can close a wait cycle with some writer, whatever order it lists
them in. The migration and its rollback therefore take all three with
NOWAIT, all or nothing, retrying with nothing held, within a bounded budget
(lock_timeout, else 30 s); past it they fail cleanly, changing nothing.

Each test is a fixed schedule, driven by events and lock-wait polling; none
relies on timing to pass. At the reviewed head 658898e, L1-L3 deadlock.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox.test_lc01b2_concurrency import (  # noqa: F401 (fixture)
    BIG,
    LOAD,
    env,
    item_revision,
    version,
)
from tests.integration.operations_inbox.test_m02_row_revision_migration import rollback_statements

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

MIGRATION = Path(__file__).resolve().parents[3] / "database" / "row_revision_migration.sql"
DEADLOCK = "40P01"


def _forward_sql() -> str:
    """The forward migration exactly as the runner executes it (the file)."""
    return MIGRATION.read_text(encoding="utf-8")


def _sqlstate(exc: BaseException | None) -> str | None:
    while exc is not None:
        code = getattr(exc, "pgcode", None) or getattr(getattr(exc, "orig", None), "pgcode", None)
        if code:
            return code
        exc = exc.__cause__ or exc.__context__
    return None


class _Run(threading.Thread):
    """Runs `work(conn)` in its own transaction on a named connection and
    records the outcome."""

    def __init__(self, engine, name, work, settings=()):
        super().__init__(daemon=True)
        self.engine, self.name, self.work, self.settings = engine, name, work, settings
        self.error: BaseException | None = None
        self.result = None

    def run(self):
        try:
            with self.engine.connect() as conn:
                conn.execute(text("reset all"))  # whatever an earlier user of this pooled connection set
                conn.execute(text(f"set application_name = '{self.name}'"))
                for setting in self.settings:
                    conn.execute(text(setting))
                conn.commit()
                try:
                    with conn.begin():
                        self.result = self.work(conn)
                finally:
                    # Pooled connection: do not hand its settings (lock_timeout,
                    # application_name) to the next test.
                    conn.execute(text("reset all"))
                    conn.commit()
        except BaseException as exc:  # recorded, asserted by the test
            self.error = exc


def _forward(conn):
    conn.exec_driver_sql(_forward_sql())


def _rollback(conn):
    for statement in rollback_statements():
        conn.execute(text(statement))


def _waiting(engine, name, timeout=20.0):
    """Until `name` is blocked or backing off (a lock wait, or the M-02
    retry sleep)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with engine.connect() as conn:
            # The condition is in SQL: pooled idle sessions keep earlier
            # attempts' application_name and must not hide the waiting one.
            row = conn.execute(text(
                "select wait_event_type, wait_event from pg_stat_activity where application_name = :n"
                " and (wait_event_type = 'Lock' or wait_event = 'PgSleep')"
            ), {"n": name}).first()
        if row:
            return row
        time.sleep(0.02)
    raise AssertionError(f"{name} never waited")


def _runner_waiting_on_m02(engine, timeout=20.0):
    """Until the runner's session executing the M-02 file is blocked or
    backing off."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with engine.connect() as conn:
            row = conn.execute(text(
                "select wait_event_type, wait_event from pg_stat_activity"
                " where position('row_revision_floor' in query) > 0 and pid <> pg_backend_pid()"
                " and (wait_event_type = 'Lock' or wait_event = 'PgSleep')"
            )).first()
        if row:
            return row
        time.sleep(0.02)
    raise AssertionError("the runner never started waiting on M-02's locks")


def _columns(engine):
    with engine.connect() as conn:
        return conn.execute(text(
            "select table_name from information_schema.columns where column_name = 'row_revision'"
            " and table_name in ('loads', 'order_intake', 'order_intake_drafts') order by 1"
        )).scalars().all()


def _hold_link_after_intake_lock(monkeypatch):
    """Pause the real link command right after it locked the work item's
    intake row (EI-1A step 1), before it touches loads."""
    from application.work_items import commands

    held, release = threading.Event(), threading.Event()
    original = commands.lock_work_item_at_revision

    def paused(*args, **kwargs):
        result = original(*args, **kwargs)
        held.set()
        assert release.wait(60)
        return result

    monkeypatch.setattr(commands, "lock_work_item_at_revision", paused)
    return held, release


def _link_in_thread(env):
    outcome = {}
    body = {"load_id": str(LOAD), "expected_row_revision": item_revision(env), "expected_load_row_revision": version(env)}

    def run():
        outcome["response"] = env["client"].post(
            f"/api/v1/work-items/{env['item']}/link-load", headers=env["headers"], json=body)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


def _assert_link_succeeded(outcome):
    response = outcome["response"]
    assert response.status_code == 200, response.text
    assert DEADLOCK not in response.text


def test_l1_link_holding_intake_then_forward_migration(env, monkeypatch):
    """The reported deadlock: link holds order_intake and goes for loads
    while the forward migration (re-run; it is idempotent) takes its locks."""
    held, release = _hold_link_after_intake_lock(monkeypatch)
    link, outcome = _link_in_thread(env)
    assert held.wait(30)
    migration = _Run(env["engine"], "m02_forward", _forward)
    migration.start()
    _waiting(env["engine"], "m02_forward")
    release.set()
    link.join(60)
    migration.join(90)
    assert not link.is_alive() and not migration.is_alive()
    assert _sqlstate(migration.error) != DEADLOCK, migration.error
    assert migration.error is None, migration.error
    _assert_link_succeeded(outcome)


def test_l2_link_holding_intake_then_rollback(env, monkeypatch):
    held, release = _hold_link_after_intake_lock(monkeypatch)
    link, outcome = _link_in_thread(env)
    assert held.wait(30)
    rollback = _Run(env["engine"], "m02_rollback", _rollback)
    rollback.start()
    _waiting(env["engine"], "m02_rollback")
    release.set()
    link.join(60)
    rollback.join(90)
    assert _sqlstate(rollback.error) != DEADLOCK, rollback.error
    assert rollback.error is None, rollback.error
    _assert_link_succeeded(outcome)
    linked_item_revision = int(outcome["response"].json()["work_item_row_revision"])
    with env["engine"].connect() as conn:
        floor = conn.execute(text("select floor_revision from row_revision_floor")).scalar_one()
    assert floor >= linked_item_revision  # the link committed before the sample


def _pre_m02_world(env):
    """M-02 rolled back (the state the forward migration starts from)."""
    with env["engine"].begin() as conn:
        _rollback(conn)
    assert _columns(env["engine"]) == []


def test_l3_fresh_forward_migration_overlapping_an_intake_then_loads_writer(env):
    from scripts.run_migrations import run

    _pre_m02_world(env)
    engine = env["engine"]
    writer = engine.connect()
    tx = writer.begin()
    try:
        writer.execute(text("select id from order_intake where id = :i for update"), {"i": env["item"]})
        outcome: dict = {}
        migration = threading.Thread(target=lambda: outcome.update(code=run(os.environ["INBOX_CERTIFICATION_DATABASE_URL"])),
                                     daemon=True)
        migration.start()
        _runner_waiting_on_m02(engine)
        writer.execute(text("update loads set status = 'Dispatched' where id = :i"), {"i": LOAD})
        tx.commit()
    finally:
        if tx.is_active:
            tx.rollback()
        writer.close()
    migration.join(90)
    assert not migration.is_alive()
    assert outcome.get("code") == 0, outcome
    assert _columns(engine) == ["loads", "order_intake", "order_intake_drafts"]
    with engine.connect() as conn:
        status, revision = conn.execute(text("select status, row_revision from loads where id = :i"), {"i": LOAD}).one()
        floor = conn.execute(text("select floor_revision from row_revision_floor")).scalar_one()
    assert status == "Dispatched" and revision == floor + 1


@pytest.mark.parametrize("first", ["loads", "order_intake_drafts"])
def test_l4_other_table_orders_do_not_deadlock_either(env, first):
    """Swapping names is not enough: a loads -> order_intake writer (the
    movement-identity trigger's order) and a drafts -> intake -> loads writer
    (movement approval) against both migration directions."""
    engine = env["engine"]
    with engine.begin() as conn:
        draft_key = conn.execute(text("select conversation_key from order_intake where id = :i"), {"i": env["item"]}).scalar_one()
        conn.execute(text(
            "insert into order_intake_drafts (conversation_key) values (:k) on conflict (conversation_key) do nothing"), {"k": draft_key})
    second = {
        "loads": [("select id from order_intake where id = :i for update", {"i": env["item"]})],
        "order_intake_drafts": [("select id from order_intake where id = :i for update", {"i": env["item"]}),
                                ("select id from loads where id = :l for share", {"l": LOAD})],
    }[first]
    opening = {
        "loads": ("select id from loads where id = :l for update", {"l": LOAD}),
        "order_intake_drafts": ("select conversation_key from order_intake_drafts where conversation_key = :k for update",
                                {"k": draft_key}),
    }[first]
    for name, work in (("m02_forward", _forward), ("m02_rollback", _rollback)):
        writer = engine.connect()
        tx = writer.begin()
        try:
            writer.execute(text(opening[0]), opening[1])
            migration = _Run(engine, name, work)
            migration.start()
            _waiting(engine, name)
            for statement, params in second:
                writer.execute(text(statement), params)
            tx.commit()
        finally:
            if tx.is_active:
                tx.rollback()
            writer.close()
        migration.join(90)
        assert migration.error is None, (name, migration.error)
        if name == "m02_rollback":
            from scripts.run_migrations import run

            assert run(os.environ["INBOX_CERTIFICATION_DATABASE_URL"]) == 0  # re-apply for the next case


def test_l5_writers_arriving_during_migration_wait_then_see_a_fresh_revision(env):
    engine = env["engine"]
    before = int(version(env))
    migration = engine.connect()
    tx = migration.begin()
    try:
        migration.exec_driver_sql(_forward_sql())  # holds its locks until commit
        with engine.connect() as writer:
            writer.execute(text("set lock_timeout = '500ms'"))
            writer.commit()
            with pytest.raises(Exception) as waited:
                with writer.begin():
                    writer.execute(text("update loads set status = 'Dispatched' where id = :i"), {"i": LOAD})
            assert _sqlstate(waited.value) == "55P03"  # it waited for the migration, then gave up
            writer.execute(text("reset lock_timeout"))  # pooled connection
            writer.commit()
        tx.commit()
    finally:
        if tx.is_active:
            tx.rollback()
        migration.close()
    with engine.begin() as conn:
        after = conn.execute(text("update loads set status = 'Dispatched' where id = :i returning row_revision"),
                             {"i": LOAD}).scalar_one()
    assert after > before


@pytest.mark.parametrize("direction", ["forward", "rollback"])
def test_l6_bounded_clean_refusal_changes_nothing(env, direction):
    engine = env["engine"]
    if direction == "forward":
        _pre_m02_world(env)
    with engine.connect() as conn:
        floor_before = conn.execute(text("select floor_revision from row_revision_floor")).scalar_one_or_none()
        recorded_before = conn.execute(text(
            "select count(*) from schema_migrations where filename = 'row_revision_migration.sql'")).scalar_one()
    columns_before = _columns(engine)
    holder = engine.connect()
    tx = holder.begin()
    try:
        holder.execute(text("select count(*) from order_intake"))  # an open reader, never released in time
        work = _forward if direction == "forward" else _rollback
        attempt = _Run(engine, f"m02_{direction}_bounded", work, settings=("set lock_timeout = '1500ms'",))
        started = time.monotonic()
        attempt.start()
        attempt.join(30)
        elapsed = time.monotonic() - started
    finally:
        tx.rollback()
        holder.close()
    assert not attempt.is_alive()
    assert _sqlstate(attempt.error) == "55P03", attempt.error
    assert "M-02" in str(attempt.error) and "nothing was changed" in str(attempt.error)
    assert 1.4 <= elapsed < 10, elapsed
    assert _columns(engine) == columns_before
    with engine.connect() as conn:
        assert conn.execute(text("select floor_revision from row_revision_floor")).scalar_one_or_none() == floor_before
        assert conn.execute(text(
            "select count(*) from schema_migrations where filename = 'row_revision_migration.sql'")).scalar_one() == recorded_before


def test_l7_no_deadlock_under_mixed_order_writers_across_migration_cycles(env):
    """Writers in every order seen in the inventory, on separate rows, run
    continuously while the migration is re-run, rolled back and re-applied.
    No session - writer or migration - may see a deadlock."""
    from scripts.run_migrations import run

    engine = env["engine"]
    url = os.environ["INBOX_CERTIFICATION_DATABASE_URL"]
    with engine.begin() as conn:
        key = conn.execute(text("select conversation_key from order_intake where id = :i"), {"i": env["item"]}).scalar_one()
        conn.execute(text(
            "insert into order_intake_drafts (conversation_key) values (:k) on conflict (conversation_key) do nothing"), {"k": key})
    orders = {
        "intake_then_loads": [("select id from order_intake where id = :i for update", {"i": env["item"]}),
                              ("select 1 from loads where id = :l", {"l": LOAD}),
                              ("update loads set status = 'Dispatched' where id = :l", {"l": LOAD})],
        "loads_then_intake": [("update loads set status = 'Dispatched' where id = :l", {"l": BIG}),
                              ("select count(*) from order_intake", {})],
        "drafts_intake_loads": [("select conversation_key from order_intake_drafts where conversation_key = :k for update",
                                 {"k": key}),
                                ("select count(*) from order_intake", {}),
                                ("select count(*) from loads", {})],
        "join_reader": [("select count(*) from loads l left join order_intake o on o.matched_load_id = l.id", {})],
    }
    stop = threading.Event()
    deadlocks: list[str] = []
    counts = {name: 0 for name in orders}

    def worker(name):
        while not stop.is_set():
            try:
                with engine.begin() as conn:
                    for statement, params in orders[name]:
                        conn.execute(text(statement), params)
                        time.sleep(0.005)  # keep each table held across the next acquisition
                counts[name] += 1
            except Exception as exc:
                if _sqlstate(exc) == DEADLOCK:
                    deadlocks.append(f"{name}: {exc}")
            time.sleep(0.02)  # an operator-paced duty cycle, not a saturated table

    def clean_refusal(error):
        return _sqlstate(error) == "55P03" and "M-02" in str(error)

    workers = [threading.Thread(target=worker, args=(name,), daemon=True) for name in orders]
    for thread in workers:
        thread.start()
    attempts, completed_cycles = [], 0
    try:
        for _ in range(3):
            forward = _Run(engine, "m02_forward_cycle", _forward)
            forward.start()
            forward.join(90)
            rollback = _Run(engine, "m02_rollback_cycle", _rollback)
            rollback.start()
            rollback.join(90)
            attempts += [forward.error, rollback.error]
            for _retry in range(5):  # the runner's re-application, retried after a clean refusal
                if run(url) == 0:
                    break
            if forward.error is None and rollback.error is None:
                completed_cycles += 1
    finally:
        stop.set()
        for thread in workers:
            thread.join(30)
    refused = sum(1 for error in attempts if error is not None)
    print(f"L7: {completed_cycles}/3 full cycles completed, {refused} clean refusal(s), writer transactions {counts}")
    assert not deadlocks, deadlocks
    assert all(error is None or clean_refusal(error) for error in attempts), attempts
    assert not any(_sqlstate(error) == DEADLOCK for error in attempts)
    assert completed_cycles >= 1, attempts
    assert all(counts.values()), counts  # every order really ran
    assert _columns(engine) == ["loads", "order_intake", "order_intake_drafts"]
