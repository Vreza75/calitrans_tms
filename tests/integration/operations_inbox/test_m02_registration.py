"""MIG-SAFETY-01: exercise M-02's real registration and commented rollback.

Only the partition runner may provision this module's exclusive database.
"""
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from scripts.run_migrations import run
from tests.integration.operations_inbox.m01_support import owned_target, sqlstate
from tests.integration.operations_inbox.test_m02_row_revision_migration import rollback_statements

pytestmark = pytest.mark.skipif(not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
                                reason="Requires a runner-owned disposable PostgreSQL partition")
FILE = "row_revision_migration.sql"
TABLES = ("loads", "order_intake", "order_intake_drafts")
BLOCKERS = {
    "table": "lock table schema_migrations in share mode",
    "insert": f"insert into schema_migrations(filename) values ('{FILE}')",
    "row": f"select id from schema_migrations where filename='{FILE}' for update",
    "sequence": "alter sequence schema_migrations_id_seq cache 1",
}


@pytest.fixture
def target():
    owned = owned_target()
    assert run(owned.url) == 0
    engine = owned.engine()
    try:
        with engine.begin() as c:
            owned.verify(c)
            c.execute(text("insert into loads(booking_number,status) values ('MIG-01','New')"))
            c.execute(text("update loads set status='Dispatched' where booking_number='MIG-01'"))
        yield owned, engine
    finally:
        engine.dispose()


def snapshot(engine):
    with engine.connect() as c:
        return {t: c.execute(text(f"select to_jsonb(r) from {t} r order by 1")).scalars().all()
                for t in (*TABLES, "row_revision_floor", "schema_migrations")}


def drop(owned, engine, name, timeout):
    with engine.connect() as c:
        try:
            with c.begin():
                owned.verify(c)
                c.execute(text("select set_config('application_name', :n, true),"
                               " set_config('lock_timeout', :t, true)"), {"n": name, "t": timeout})
                for statement in rollback_statements():
                    c.execute(text(statement))
        except Exception as exc:
            assert sqlstate(exc) == "55P03" and "M-02" in str(exc), exc
            return 1
        finally:
            assert c.execute(text("show lock_timeout")).scalar_one() == "0"
    return 0


def observe(engine, name, blocker, sequence, task):
    # Require a live, identified backend and blocker before drawing any conclusion.
    deadline = time.monotonic() + 8
    while not task.done() and time.monotonic() < deadline:
        with engine.connect() as c:
            row = c.execute(text("""
                select pid, wait_event, :b = any(pg_blocking_pids(pid)),
                       array(select relname from pg_locks l join pg_class t on l.relation=t.oid
                             where l.pid=a.pid and l.granted and l.database=a.datid
                             and t.relname in ('loads','order_intake','order_intake_drafts','schema_migrations'))
                from pg_stat_activity a where datname=current_database()
                and application_name=:name and state='active'
            """), {"name": name, "b": blocker}).first()
            if row and sequence and row[2] and set(TABLES) <= set(row[3]):
                return
            if row and not sequence and row[1] == "PgSleep" and not row[3]:
                c.execute(text("set local lock_timeout='200ms'"))
                for table in TABLES:
                    c.execute(text(f"select 1 from {table} limit 1"))
                return
        time.sleep(.005)
    pytest.fail("No observed retry without partial locks, or no observed sequence wait")


@pytest.mark.parametrize("direction,kind,ms", [
    ("forward", "table", 0), ("forward", "table", 600), ("forward", "insert", 600),
    ("forward", "sequence", 600), ("forward", "sequence", 0),
    ("rollback", "table", 600), ("rollback", "row", 600), ("rollback", "row", 0),
])
def test_registration_contention(target, direction, kind, ms):
    owned, engine = target
    name = "m02_" + uuid.uuid4().hex
    timeout = f"{ms}ms" if ms else "0"
    url = make_url(owned.url).update_query_dict({"application_name": name,
                                                "options": f"-c lock_timeout={timeout}"})
    if direction == "forward":
        with engine.begin() as c:
            owned.verify(c)
            c.execute(text("delete from schema_migrations where filename=:f"), {"f": FILE})
    before = snapshot(engine)
    with ThreadPoolExecutor(1) as pool, engine.connect() as b:
        owned.verify(b)
        b.execute(text(BLOCKERS[kind]))
        pid = b.execute(text("select pg_backend_pid()")).scalar_one()
        start = time.monotonic()
        if direction == "forward":
            task = pool.submit(run, url.render_as_string(hide_password=False))
        else:
            task = pool.submit(drop, owned, engine, name, timeout)
        observe(engine, name, pid, kind == "sequence", task)
        budget = ms / 1000 or 30
        assert task.result(timeout=budget + 4) == 1
        elapsed = time.monotonic() - start
        print(f"MIG-SAFETY-01 {direction} {kind} {timeout}: refused after {elapsed:.3f}s")
        assert budget <= elapsed < budget + 3
    assert snapshot(engine) == before
    if direction == "rollback":
        assert drop(owned, engine, name, timeout) == 0
    assert run(owned.url) == 0
    after = snapshot(engine)
    assert sum(r["filename"] == FILE for r in after["schema_migrations"]) == 1
    if direction == "forward":
        for table in (*TABLES, "row_revision_floor"):
            assert after[table] == before[table]
    else:
        floor = after["row_revision_floor"][0]["floor_revision"]
        assert floor >= max(r["row_revision"] for r in before["loads"])
        assert after["loads"] == [dict(r, row_revision=floor + 1) for r in before["loads"]]


@pytest.mark.parametrize("caller,expected", [("0", "30s"), ("2min", "2min")])
def test_timeout_scope_on_the_same_connection(target, caller, expected):
    from tests.integration.operations_inbox.test_m02_row_revision_migration import MIGRATION

    owned, engine = target
    with engine.connect() as c:
        owned.verify(c)
        original = c.execute(text("show lock_timeout")).scalar_one()
        c.execute(text("select set_config('lock_timeout', :caller, false)"), {"caller": caller})
        c.commit()
        try:
            for sql in (MIGRATION.read_text(encoding="utf-8"), ";\n".join(rollback_statements())):
                for commit in (False, True):
                    with c.begin():
                        owned.verify(c)
                        c.exec_driver_sql(sql)
                        assert c.execute(text("show lock_timeout")).scalar_one() == expected
                        if not commit:
                            c.rollback()
                    assert c.execute(text("show lock_timeout")).scalar_one() == caller
                    c.commit()
        finally:
            c.rollback()
            c.execute(text("select set_config('lock_timeout', :value, false)"), {"value": original})
            c.commit()
    assert run(owned.url) == 0
