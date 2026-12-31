"""MIG-SAFETY-01. The runner's INSERT and the rollback's DELETE share M-02's lock contract."""
from __future__ import annotations

import io
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from scripts.run_migrations import run
from tests.integration.operations_inbox.m01_support import owned_target, sqlstate
from tests.integration.operations_inbox.test_m02_row_revision_migration import MIGRATION, TABLES, rollback_statements

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"), reason="Requires a disposable PostgreSQL partition",
)

ROW = "filename = 'row_revision_migration.sql'"
BLOCK = {
    "table": "lock table schema_migrations in share mode",
    "insert": "insert into schema_migrations (filename) values ('row_revision_migration.sql')",
    "update": f"update schema_migrations set filename = filename where {ROW}",
    "row": f"select 1 from schema_migrations where {ROW} for update",
    "sequence": "alter sequence schema_migrations_id_seq cache 1",
}


def migrate(url):
    with redirect_stdout(io.StringIO()) as log:
        result = run(url)
    return result, log.getvalue()


def rollback(conn):
    for statement in rollback_statements():
        conn.exec_driver_sql(statement)


@pytest.fixture(scope="module")
def target():
    # Claim the runner-issued fresh database before installing or seeding anything.
    owned = owned_target()
    assert migrate(owned.url)[0] == 0
    engine = owned.engine()
    try:
        with engine.begin() as c:
            owned.verify(c)
            c.exec_driver_sql("insert into loads (booking_number, status) values ('MIG01', 'New')")
            c.exec_driver_sql("insert into order_intake (source, raw_text, parsed_data, intake_status,"
                              " conversation_key, review_status) values ('manual','x','{}','Synced','MIG01','Open')")
            c.exec_driver_sql("insert into order_intake_drafts (conversation_key, draft_status)"
                              " values ('MIG01', 'Pending')")
            c.exec_driver_sql("update loads set status = status")
            rollback(c)  # start with a real, nonzero retained floor
        yield owned, engine
    finally:
        engine.dispose()


def snapshot(engine):
    with engine.connect() as c:
        return {
            "data": [c.exec_driver_sql(f"select to_jsonb(t) from {t} t").scalar_one() for t in TABLES],
            "floor": c.exec_driver_sql("select * from row_revision_floor").one(),
            "registrations": c.exec_driver_sql("select * from schema_migrations order by id").all(),
            "triggers": c.execute(text("select oid, tgname, tgenabled from pg_trigger"
                                       " where tgfoid = to_regproc('bump_row_revision') order by oid")).all(),
        }


def attempt(owned, direction, name, timeout):
    if direction == "forward":
        url = make_url(owned.url).update_query_dict({"application_name": name})
        if timeout:
            url = url.update_query_dict({"options": f"-c lock_timeout={timeout}"})
        return migrate(url.render_as_string(hide_password=False))

    engine = owned.engine(connect_args={"application_name": name})
    try:
        with engine.begin() as c:
            owned.verify(c)
            if timeout:
                c.execute(text("select set_config('lock_timeout', :t, true)"), {"t": timeout})
            rollback(c)
        return 0, ""
    except Exception as exc:
        return sqlstate(exc), str(exc)
    finally:
        engine.dispose()


# Resolve the unique worker in this database and pin its PID. PgSleep in the lock block
# proves it actually encountered the held blocker. An idle connection proves nothing.
OBSERVE = text("""
    select a.pid, a.wait_event_type, a.wait_event,
           array(select c.relname from pg_locks l join pg_class c on c.oid = l.relation
                 where l.pid = a.pid and l.database = a.datid and l.granted and c.relname in
                   ('loads','order_intake','order_intake_drafts','schema_migrations')) as held,
           :blocker = any(pg_blocking_pids(a.pid)) as queued
    from pg_stat_activity a
    where a.datname = current_database() and a.application_name = :name and a.state = 'active'
""")


def observe(engine, future, name, blocker, sequence):
    deadline = time.monotonic() + 10
    pid = None
    with engine.connect() as c:
        while not future.done() and time.monotonic() < deadline:
            row = c.execute(OBSERVE, {"name": name, "blocker": blocker}).one_or_none()
            c.rollback()  # a new activity snapshot
            if row:
                pid = pid or row.pid
                assert row.pid == pid
                if sequence:
                    if row.queued:
                        assert set(TABLES) <= set(row.held)
                        return
                else:
                    assert not row.queued, row
                    if row.wait_event == "PgSleep" and not row.held:
                        return
            time.sleep(0.005)
    pytest.fail("no server-side evidence of the expected contention")


def check_writes(engine):
    with engine.connect() as c:
        c.exec_driver_sql("set local lock_timeout = '200ms'")
        for table, column in zip(TABLES, ("status", "review_status", "draft_status")):
            assert c.exec_driver_sql(f"update {table} set {column} = {column}").rowcount == 1
        c.rollback()  # probe without changing business data or revisions


@pytest.mark.parametrize("direction,block,timeout", [
    ("forward", "table", None),
    ("forward", "table", "500ms"),
    ("forward", "insert", "500ms"),
    ("forward", "sequence", "500ms"),
    ("rollback", "table", "500ms"),
    ("rollback", "update", "500ms"),
    ("rollback", "row", "500ms"),
    ("rollback", "row", None),
])
def test_registration_refusal_and_retry(target, direction, block, timeout):
    owned, engine = target
    assert migrate(owned.url)[0] == 0
    with engine.begin() as c:
        owned.verify(c)
        c.exec_driver_sql("update loads set status = status")
        if direction == "forward":
            rollback(c)
    before = snapshot(engine)
    name = "m02_" + uuid.uuid4().hex
    budget = 0.5 if timeout else 30
    with ThreadPoolExecutor(max_workers=1) as worker, engine.connect() as blocker:
        owned.verify(blocker)
        blocker.exec_driver_sql(BLOCK[block])
        pid = blocker.exec_driver_sql("select pg_backend_pid()").scalar_one()
        start = time.monotonic()
        future = worker.submit(attempt, owned, direction, name, timeout)
        observe(engine, future, name, pid, block == "sequence")
        if block != "sequence":
            check_writes(engine)
        state, message = future.result(timeout=budget + 5)
        elapsed = time.monotonic() - start
        assert budget - 0.05 <= elapsed < budget + 4, elapsed
        assert state == (1 if direction == "forward" else "55P03"), message
        if block == "sequence":
            assert "lock timeout" in message
        else:
            assert "M-02:" in message and "nothing was changed" in message
        # Observe the committed state before the competing transaction can finish.
        assert snapshot(engine) == before
    print(f"{direction} {block} {timeout or 'default'} refused in {elapsed:.3f}s")
    if direction == "rollback":
        with engine.begin() as c:
            owned.verify(c)
            rollback(c)
        rolled = snapshot(engine)
        assert rolled["floor"].floor_revision == max(row["row_revision"] for row in before["data"])
        assert not rolled["triggers"]
        assert not any(r.filename == MIGRATION.name for r in rolled["registrations"])
    assert migrate(owned.url)[0] == 0
    after = snapshot(engine)
    assert sum(r.filename == MIGRATION.name for r in after["registrations"]) == 1
    assert len(after["triggers"]) == 3
    assert after["data"] == [dict(row, row_revision=after["floor"].floor_revision + 1) for row in before["data"]]
    assert migrate(owned.url)[0] == 0 and snapshot(engine) == after


def test_runner_retries_when_registration_becomes_available(target):
    owned, engine = target
    assert migrate(owned.url)[0] == 0
    with engine.begin() as c:
        owned.verify(c)
        rollback(c)
    before = snapshot(engine)
    name = "m02_" + uuid.uuid4().hex
    with ThreadPoolExecutor(max_workers=1) as worker, engine.connect() as blocker:
        owned.verify(blocker)
        blocker.exec_driver_sql(BLOCK["table"])
        pid = blocker.exec_driver_sql("select pg_backend_pid()").scalar_one()
        future = worker.submit(attempt, owned, "forward", name, "5s")
        observe(engine, future, name, pid, sequence=False)
        blocker.rollback()
        assert future.result(timeout=10)[0] == 0
    after = snapshot(engine)
    assert after["floor"] == before["floor"]
    assert sum(r.filename == MIGRATION.name for r in after["registrations"]) == 1
    assert after["data"] == [dict(row, row_revision=before["floor"].floor_revision + 1) for row in before["data"]]


@pytest.mark.parametrize("direction", ["forward", "rollback"])
@pytest.mark.parametrize("caller,during", [("0", "30s"), ("725ms", "725ms")])
def test_transaction_local_timeout(target, direction, caller, during):
    owned, engine = target
    assert migrate(owned.url)[0] == 0
    with engine.connect() as c:
        c.execute(text("select set_config('lock_timeout', :t, false)"), {"t": caller})
        c.commit()
        try:
            with c.begin():
                owned.verify(c)
                if direction == "forward":
                    c.exec_driver_sql(MIGRATION.read_text(encoding="utf-8"))
                else:
                    rollback(c)
                assert c.exec_driver_sql("show lock_timeout").scalar_one() == during
            assert c.exec_driver_sql("show lock_timeout").scalar_one() == caller
        finally:
            c.exec_driver_sql("reset lock_timeout")
            c.commit()
