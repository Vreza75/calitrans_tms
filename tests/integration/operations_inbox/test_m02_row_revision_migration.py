"""M-02 (LC-01B.2-P2-CLOSURE): database-managed row revisions.

Disposable PostgreSQL only (certified on 16 and 17.12). Exercises the
committed migration file and the rollback block exactly as written in it:

M1 runner applies it after the full chain; a re-run changes nothing
M2 inserts start at the base; clients cannot set a revision; check >= 1
M3 repeated updates in one transaction get consecutive revisions
M4 concurrent writers: every revision distinct, none lost
M5 adjacent BIGINT ids keep independent revisions
M6 rollback removes what M-02 added, keeps audit timestamps and both
   updated_at triggers, and records the floor
M7 after rollback and re-application no revision issued before the
   rollback can match again (the enforceable reapply safeguard)
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest
from sqlalchemy import text

from db_client import get_engine
from tests.integration.operations_inbox.harness import (
    require_scratch_database_url,
    reset_scratch_data,
    reset_scratch_schema,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

MIGRATION = Path(__file__).resolve().parents[3] / "database" / "row_revision_migration.sql"
TABLES = ("loads", "order_intake", "order_intake_drafts")
BIG = 2**53 + 1
ADJACENT = 2**53


def rollback_statements() -> list[str]:
    """The rollback block as committed at the end of the migration file."""
    lines = MIGRATION.read_text(encoding="utf-8").splitlines()
    start = lines.index("-- begin;") + 1
    end = lines.index("-- commit;")
    body = "\n".join(line[3:] if line.startswith("-- ") else line[2:] for line in lines[start:end])
    # Split on ";" outside $$-quoted bodies (the R3 lock block is a DO block).
    statements, current, quoted = [], [], False
    for part in body.split("$$"):
        if quoted:
            current.append("$$" + part + "$$")
        else:
            pieces = part.split(";")
            current.append(pieces[0])
            for piece in pieces[1:]:
                statements.append("".join(current))
                current = [piece]
        quoted = not quoted
    statements.append("".join(current))
    return [statement.strip() for statement in statements if statement.strip()]


def rollback(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("set local lock_timeout to default"))  # the default budget, whatever the pool carries
        for statement in rollback_statements():
            conn.execute(text(statement))


def reapply(url) -> None:
    reset_scratch_schema(url)  # scripts/run_migrations.run: applies what is not recorded


@pytest.fixture
def db():
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    reset_scratch_data(url)
    engine = get_engine(url)
    with engine.begin() as conn:
        conn.execute(text(
            "insert into loads (id, booking_number, status) values (:a, 'M02-A', 'New'), (:b, 'M02-B', 'New')"
        ), {"a": BIG, "b": ADJACENT})
        item = conn.execute(text(
            "insert into order_intake (source, raw_text, parsed_data, intake_status, conversation_key, review_status)"
            " values ('manual', 'x', '{}'::jsonb, 'Synced', 'M02-KEY', 'Open') returning id"
        )).scalar_one()
        conn.execute(text("insert into order_intake_drafts (conversation_key, draft_status) values ('M02-KEY', 'Pending')"))
    yield {"url": url, "engine": engine, "item": item}
    reapply(url)  # leave a shared database migrated, whatever a test did


def revision(engine, table="loads", where="id = :id", **params):
    params = params or {"id": BIG}
    with engine.connect() as conn:
        return conn.execute(text(f"select row_revision from {table} where {where}"), params).scalar_one()


def floor(engine):
    with engine.connect() as conn:
        return conn.execute(text(
            "select coalesce((select floor_revision from row_revision_floor where singleton), 0)"
        )).scalar_one()


def test_m1_applied_by_the_runner_and_idempotent(db):
    engine = db["engine"]
    base = floor(engine) + 1
    with engine.connect() as conn:
        columns = conn.execute(text(
            "select table_name, data_type, is_nullable from information_schema.columns "
            "where column_name = 'row_revision' order by table_name"
        )).all()
        triggers = conn.execute(text(
            "select tgname from pg_trigger where tgname like 'trg_%_row_revision' order by tgname"
        )).scalars().all()
        recorded = conn.execute(text(
            "select count(*) from schema_migrations where filename = 'row_revision_migration.sql'"
        )).scalar_one()
    assert [tuple(c) for c in columns] == [(t, "bigint", "NO") for t in TABLES]
    assert triggers == sorted(f"trg_{t}_row_revision" for t in TABLES)
    assert recorded == 1
    assert revision(engine) == base
    with engine.begin() as conn:
        conn.execute(text(MIGRATION.read_text(encoding="utf-8")))  # manual re-run
    assert revision(engine) == base
    assert floor(engine) + 1 == base


def test_m2_inserts_start_at_base_and_clients_cannot_set_revisions(db):
    engine = db["engine"]
    base = floor(engine) + 1
    with engine.begin() as conn:
        created = conn.execute(text(
            "insert into loads (booking_number, status, row_revision) values ('M02-C', 'New', 99) "
            "returning row_revision"
        )).scalar_one()
        forced = conn.execute(text(
            "update loads set row_revision = 1 where id = :id returning row_revision"
        ), {"id": BIG}).scalar_one()
    assert created == base
    assert forced == base + 1
    with pytest.raises(Exception, match="row_revision_positive"):
        with engine.begin() as conn:
            conn.execute(text("alter table loads disable trigger trg_loads_row_revision"))
            conn.execute(text("update loads set row_revision = 0 where id = :id"), {"id": BIG})


def test_m3_repeated_updates_in_one_transaction_get_consecutive_revisions(db):
    engine = db["engine"]
    start = revision(engine)
    seen = []
    with engine.begin() as conn:
        for status in ("Booking Verified", "Ready to Dispatch", "New"):
            seen.append(conn.execute(text(
                "update loads set status = :s where id = :id returning row_revision, updated_at"
            ), {"s": status, "id": BIG}).one())
    assert [r for r, _ in seen] == [start + 1, start + 2, start + 3]
    assert len({u for _, u in seen}) == 1  # updated_at could not tell them apart
    for table, where in (("order_intake", f"id = {int(db['item'])}"),
                         ("order_intake_drafts", "conversation_key = 'M02-KEY'")):
        first = _scalar(engine, f"select row_revision from {table} where {where}")
        with engine.begin() as conn:
            for _ in range(2):
                conn.execute(text(f"update {table} set conversation_key = conversation_key where {where}"))
        assert _scalar(engine, f"select row_revision from {table} where {where}") == first + 2, table


def _scalar(engine, sql):
    with engine.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


def test_m4_concurrent_writers_get_distinct_revisions(db):
    engine = db["engine"]
    start = revision(engine)
    sessions, updates = 8, 50
    results: list[int] = []
    lock = threading.Lock()

    def worker(n):
        got = []
        for i in range(updates):
            with engine.begin() as conn:
                got.append(conn.execute(text(
                    "update loads set dispatcher_notes = :n where id = :id returning row_revision"
                ), {"n": f"s{n}-{i}", "id": BIG}).scalar_one())
        with lock:
            results.extend(got)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(sessions)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(results) == len(set(results)) == sessions * updates
    assert revision(engine) == start + sessions * updates
    assert sorted(results) == list(range(start + 1, start + sessions * updates + 1))


def test_m5_adjacent_bigint_ids_keep_independent_revisions(db):
    engine = db["engine"]
    adjacent = revision(engine, id=ADJACENT)
    with engine.begin() as conn:
        for _ in range(3):
            conn.execute(text("update loads set status = 'New' where id = :id"), {"id": BIG})
    assert revision(engine, id=ADJACENT) == adjacent
    with engine.connect() as conn:
        exact = conn.execute(text("select id::text, row_revision::text from loads where id = :id"),
                             {"id": BIG}).one()
    assert exact[0] == "9007199254740993"


def test_m6_rollback_removes_m02_and_keeps_audit_timestamps(db):
    engine = db["engine"]
    with engine.begin() as conn:
        for _ in range(6):
            conn.execute(text("update loads set status = 'New' where id = :id"), {"id": BIG})
    highest = revision(engine)
    with engine.connect() as conn:
        audit_before = conn.execute(text("select id, updated_at from loads order by id")).all()
    rollback(engine)
    with engine.connect() as conn:
        assert conn.execute(text(
            "select count(*) from information_schema.columns where column_name = 'row_revision'")).scalar_one() == 0
        assert conn.execute(text("select count(*) from pg_proc where proname = 'bump_row_revision'")).scalar_one() == 0
        assert conn.execute(text(
            "select count(*) from pg_constraint where conname like '%_row_revision_positive'")).scalar_one() == 0
        assert sorted(conn.execute(text(
            "select tgname from pg_trigger where tgname in ('trg_loads_updated_at', "
            "'trg_order_intake_drafts_updated_at')")).scalars().all()) == [
            "trg_loads_updated_at", "trg_order_intake_drafts_updated_at"]
        assert conn.execute(text(
            "select count(*) from schema_migrations where filename = 'row_revision_migration.sql'")).scalar_one() == 0
        assert conn.execute(text("select id, updated_at from loads order by id")).all() == audit_before
    assert floor(engine) >= highest


def test_m7_after_rollback_and_reapply_no_obsolete_revision_can_match(db):
    """The enforceable safeguard: every revision issued before a rollback is
    <= the recorded floor, every revision after re-application is > it, so a
    request carrying an obsolete revision is refused by the guarded write
    itself - independent of any client session being reloaded."""
    engine, url = db["engine"], db["url"]
    held = {}
    for cycle in range(2):  # two rollback/reapply cycles: the floor only grows
        with engine.begin() as conn:
            for _ in range(3 + cycle):
                conn.execute(text("update loads set status = 'New' where id = :id"), {"id": BIG})
            held[cycle] = conn.execute(text("select id, row_revision from loads")).all()
        with engine.connect() as conn:
            audit = conn.execute(text("select id, updated_at from loads order by id")).all()
        rollback(engine)
        recorded = floor(engine)
        assert recorded >= max(r for _, r in held[cycle])
        reapply(url)
        with engine.connect() as conn:
            assert conn.execute(text("select id, updated_at from loads order by id")).all() == audit
            current = dict(conn.execute(text("select id, row_revision from loads")).all())
        assert set(current.values()) == {recorded + 1}
        with engine.begin() as conn:
            assert conn.execute(text(
                "insert into loads (booking_number, status) values ('M02-NEW', 'New') returning row_revision"
            )).scalar_one() == recorded + 1
        # Every revision held from any earlier cycle is refused, before and
        # after further writes.
        for _ in range(3):
            for earlier in held.values():
                for load_id, old in earlier:
                    with engine.begin() as conn:
                        matched = conn.execute(text(
                            "update loads set status = status where id = :id and row_revision = :r returning 1"
                        ), {"id": load_id, "r": old}).first()
                    assert matched is None, (load_id, old)
            with engine.begin() as conn:
                conn.execute(text("update loads set dispatcher_notes = 'moving on' where id = :id"), {"id": BIG})


# --- M8: rollback serialized against writers (LC-01B.2-R2-CLOSURE, R2-P2-02) ---
#
# The floor must cover every revision ever issued, including one written by
# a transaction that overlaps the rollback. Otherwise re-application seeds
# a row at a revision a client already holds, and that obsolete request
# matches again.

def _fresh(url):
    reset_scratch_schema(url)
    reset_scratch_data(url)
    engine = get_engine(url)
    with engine.begin() as conn:
        conn.execute(text("insert into loads (id, booking_number, status) values (:a, 'M08-A', 'New'), (:b, 'M08-B', 'New')"),
                     {"a": BIG, "b": ADJACENT})
        conn.execute(text("insert into order_intake (source, raw_text, parsed_data, intake_status, conversation_key, review_status)"
                          " values ('manual', 'x', '{}'::jsonb, 'Synced', 'M08-KEY', 'Open')"))
        for _ in range(3):  # BIG holds the highest revision issued
            conn.execute(text("update loads set booking_number = booking_number where id = :i"), {"i": BIG})
    return engine


def _max_revision(conn) -> int:
    return conn.execute(text(
        "select greatest((select max(row_revision) from loads), (select max(row_revision) from order_intake),"
        " coalesce((select max(row_revision) from order_intake_drafts), 0))"
    )).scalar_one()


def _min_revision(conn) -> int:
    return conn.execute(text(
        "select least((select min(row_revision) from loads), (select min(row_revision) from order_intake))"
    )).scalar_one()


def _wait_until_waiting_on_a_lock(engine, application_name, timeout=20.0):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with engine.connect() as conn:
            if conn.execute(text(
                "select count(*) from pg_stat_activity where application_name = :n"
                " and (wait_event_type = 'Lock' or wait_event = 'PgSleep')"  # R3: it backs off holding nothing
            ), {"n": application_name}).scalar_one():
                return
        time.sleep(0.05)
    raise AssertionError(f"{application_name} never waited on a lock")


def _rollback_in_thread(engine, statements, errors, application_name="m02_rollback"):
    def run():
        try:
            with engine.connect() as conn:
                conn.execute(text(f"set application_name = '{application_name}'"))
                conn.commit()
                with conn.begin():
                    for statement in statements:
                        conn.execute(text(statement))
        except Exception as exc:  # pragma: no cover - surfaced by the assertion below
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def test_m8a_writer_in_flight_when_rollback_starts_is_covered_by_the_floor():
    url = require_scratch_database_url()
    engine = _fresh(url)
    writer = engine.connect()
    writer_tx = writer.begin()
    issued = writer.execute(text("update loads set status = 'Dispatched' where id = :i returning row_revision"),
                            {"i": BIG}).scalar_one()
    errors: list[Exception] = []
    try:
        thread = _rollback_in_thread(engine, rollback_statements(), errors)
        _wait_until_waiting_on_a_lock(engine, "m02_rollback")
        writer_tx.commit()  # the in-flight revision is issued while the rollback runs
    finally:
        if writer_tx.is_active:
            writer_tx.rollback()
        writer.close()
    thread.join(60)
    assert not thread.is_alive() and not errors, errors
    with engine.connect() as conn:
        floor = conn.execute(text("select floor_revision from row_revision_floor")).scalar_one()
    assert floor >= issued, f"floor {floor} misses revision {issued} committed during the rollback"
    reapply(url)
    with engine.connect() as conn:
        assert _min_revision(conn) > issued


def test_m8b_writer_arriving_during_rollback_waits_and_obsolete_revisions_stay_invalid():
    url = require_scratch_database_url()
    engine = _fresh(url)
    statements = rollback_statements()
    with engine.begin() as conn:  # existing permissions must survive rollback and re-application
        conn.execute(text("do $$ begin if not exists (select 1 from pg_roles where rolname = 'm02_reader') then"
                          " create role m02_reader nologin; end if; end $$"))
        conn.execute(text("grant select on loads, order_intake to m02_reader"))
    acl = "select relname, relacl::text from pg_class where relname in ('loads', 'order_intake', 'order_intake_drafts') order by 1"
    with engine.connect() as conn:
        issued = _max_revision(conn)
        acl_before = conn.execute(text(acl)).all()
    rollback_conn = engine.connect()
    rollback_conn.execute(text("reset all"))  # its lock budget is lock_timeout: start from the default
    rollback_conn.commit()
    rollback_tx = rollback_conn.begin()
    try:
        # Run the rollback up to and including the floor sample.
        sample = next(i for i, s in enumerate(statements) if s.lower().startswith("insert into row_revision_floor"))
        for statement in statements[: sample + 1]:
            rollback_conn.execute(text(statement))
        # A writer arrives after the sample: it must wait for the rollback.
        with engine.connect() as writer:
            writer.execute(text("set lock_timeout = '1500ms'"))
            writer.commit()
            try:
                with writer.begin():
                    issued = max(issued, writer.execute(text(
                        "update loads set status = 'Dispatched' where id = :i returning row_revision"), {"i": BIG}
                    ).scalar_one())
                blocked = False
            except Exception as exc:
                assert "lock timeout" in str(exc).lower(), exc
                blocked = True
            writer.execute(text("reset lock_timeout"))  # pooled connection
            writer.commit()
        for statement in statements[sample + 1:]:
            rollback_conn.execute(text(statement))
        rollback_tx.commit()
    finally:
        if rollback_tx.is_active:
            rollback_tx.rollback()
        rollback_conn.close()
    with engine.begin() as conn:  # writes between rollback and re-application
        conn.execute(text("update loads set status = 'Delivered' where id = :i"), {"i": BIG})
        conn.execute(text("update order_intake set review_status = 'Closed'"))
    reapply(url)
    with engine.connect() as conn:
        assert _min_revision(conn) > issued, "a revision issued before the rollback matches again"
        held = conn.execute(text("update loads set status = 'New' where id = :i and row_revision = :r returning id"),
                            {"i": BIG, "r": issued}).first()
        assert conn.execute(text(acl)).all() == acl_before
    assert held is None
    assert blocked, "a writer committed a revision after the floor was sampled"
