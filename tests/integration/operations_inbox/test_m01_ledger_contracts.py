"""M-01 (LC-01B.3A): command-request ledger contracts on disposable PostgreSQL.

Ported from the certified design validator (PR #42, revision 8.2): claim and
outcome atomicity, replay, immutable account/command/aggregate identity,
exact BIGINT handling, admission expiry, indefinite retention, read-only
retained-outcome lookup, READ COMMITTED enforcement, concurrent duplicate
claims, claim against close, and bounded waits (caller timeouts preserved).
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox.m01_support import (
    CMD,
    H,
    LOAD_ID,
    OTHER_CMD,
    OTHER_LOAD,
    ms_ago,
    open_ledger,
    sqlstate,
    uuid7,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)


@pytest.fixture
def ledger():
    handle = open_ledger()
    yield handle
    handle.cleanup()


def raw_claim_error(ledger, request_id, *, created_at=None):
    """A direct insert of a completed command row (the stamp trigger alone decides)."""
    try:
        with ledger.engine.begin() as c:
            c.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command,"
                           " hash_version, request_hash, result, completed_at, created_at) values ('load', 1, :a, :r,"
                           " :cmd, 1, :h, '{}'::jsonb, now(), coalesce(cast(:t as timestamptz), now()))"),
                      {"a": ledger.acct, "r": request_id, "cmd": CMD, "h": H, "t": created_at})
        return None
    except Exception as exc:  # noqa: BLE001
        return sqlstate(exc)


# ------------------------------------------------------------------------------------------- claim and identity
def test_claim_and_outcome_commit_together_with_exact_bigint(ledger):
    rid = uuid7()
    claimed = ledger.claim(rid)
    with ledger.engine.connect() as c:
        aggregate, result = c.execute(text("select aggregate_id, result from command_requests where id = :i"),
                                      {"i": claimed[1]}).one()
    assert claimed[0] == "claimed"
    assert aggregate == LOAD_ID == 9007199254740993 and result == {"n": 1}
    assert ledger.claim(rid) == ("replay", claimed[1], {"n": 1})


def test_a_claim_without_its_outcome_cannot_commit(ledger):
    with pytest.raises(Exception) as exc:
        with ledger.engine.begin() as c:
            ledger.claim_in(uuid7(), complete=False)(c)
    assert sqlstate(exc.value) == "23000"
    with ledger.engine.connect() as c:
        tx = c.begin()
        ledger.claim_in(uuid7(), complete=False)(c)
        with pytest.raises(Exception) as early:
            c.execute(text("set constraints all immediate"))
        tx.rollback()
    assert sqlstate(early.value) == "23000"


def test_identity_is_immutable_and_the_outcome_is_written_once(ledger):
    rid = uuid7()
    row_id = ledger.claim(rid)[1]
    for statement in ("update command_requests set account_id = :o where id = :i",
                      "update command_requests set request_hash = decode(repeat('ff', 32), 'hex') where id = :i",
                      "update command_requests set result = '{}'::jsonb where id = :i",
                      "update command_requests set kind = 'closed' where id = :i",
                      "update command_requests set command = 'documents.attach' where id = :i",
                      "update command_requests set aggregate_id = 5 where id = :i"):
        assert ledger.statement_err(statement, o=ledger.other, i=row_id) == "23000", statement


def test_the_same_id_under_another_command_load_or_hash_is_refused(ledger):
    rid = uuid7()
    ledger.claim(rid)
    assert [ledger.claim_err(rid, command=OTHER_CMD), ledger.claim_err(rid, load=OTHER_LOAD),
            ledger.claim_err(rid, hsh=bytes(32))] == ["P4E05", "P4E05", "P4E05"]
    assert ledger.lookup(rid, command=OTHER_CMD)[1] == "P4E05"
    assert ledger.lookup(rid, load=OTHER_LOAD)[1] == "P4E05"
    assert ledger.close(rid, command=OTHER_CMD)[1] == "P4E05"


def test_adjacent_bigint_loads_are_distinct_identities(ledger):
    first, second = uuid7(), uuid7()
    ledger.claim(first, load=LOAD_ID)
    ledger.claim(second, load=LOAD_ID + 1)
    assert ledger.lookup(first, load=LOAD_ID)[0][0] == "committed"
    assert ledger.lookup(first, load=LOAD_ID + 1)[1] == "P4E05"
    assert ledger.lookup(second, load=LOAD_ID + 1)[0][0] == "committed"


def test_row_shape_rules_for_closed_and_command_rows(ledger):
    codes = []
    for statement in (
            "insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, kind,"
            " hash_version, request_hash, result, completed_at) values ('load', 1, :a, :r, :cmd, 'closed', 1, :h,"
            " '{}'::jsonb, now())",
            "insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, result,"
            " completed_at) values ('load', 1, :a, :r, :cmd, '{}'::jsonb, now())",
            "insert into command_requests (account_id, request_id, command, hash_version, request_hash, result,"
            " completed_at) values (:a, :r, :cmd, 1, :h, '{}'::jsonb, now())"):
        codes.append(ledger.statement_err(statement, a=ledger.acct, r=uuid7(), cmd=CMD, h=H))
    assert codes == ["23514", "23514", "23502"]


# ------------------------------------------------------------------------------------- account and command scope
def test_a_request_id_is_scoped_to_its_account(ledger):
    rid = uuid7()
    ledger.claim(rid)
    other = ledger.claim(rid, account=ledger.other)
    assert other[0] == "claimed"
    assert ledger.lookup(rid, account=ledger.other)[0] == ("committed", {"n": 1})
    stranger = uuid7()
    ledger.claim(stranger)
    assert ledger.lookup(stranger, account=ledger.other)[0][0] == "no_record"   # never another account's row


def test_an_account_with_ledger_rows_cannot_be_deleted(ledger):
    ledger.claim(uuid7())
    assert ledger.statement_err("delete from app_users where id = :a", a=ledger.acct) == "23503"


# ------------------------------------------------------------------------------------------------------- expiry
def test_admission_window_and_id_format(ledger):
    assert raw_claim_error(ledger, uuid.uuid4()) == "P4E03"
    assert raw_claim_error(ledger, uuid7(ms_ago(24 * 3600 + 60))) == "P4E01"
    assert raw_claim_error(ledger, uuid7(ms_ago(-6 * 60))) == "P4E02"
    assert raw_claim_error(ledger, uuid7(ms_ago(23 * 3600))) is None
    assert raw_claim_error(ledger, uuid7(ms_ago(-4 * 60))) is None


def test_admission_time_and_issue_time_come_from_the_server_and_the_id(ledger):
    issued_ms = ms_ago(3600)
    rid = uuid7(issued_ms)
    raw_claim_error(ledger, rid, created_at="2000-01-01T00:00:00Z")
    assert ledger.scalar("select created_at > now() - interval '1 minute' and"
                         " abs(extract(epoch from issued_at - to_timestamp(:ms / 1000.0))) < 0.001"
                         " from command_requests where request_id = :r", r=rid, ms=issued_ms)


def test_exact_expiry_boundaries(ledger):
    with ledger.engine.connect() as c:
        issued = c.execute(text("select clock_timestamp()")).scalar_one()
        states = c.execute(text(
            "select command_request_window_state(:i, :i - interval '5 minutes'),"
            " command_request_window_state(:i, :i - interval '5 minutes' - interval '1 millisecond'),"
            " command_request_window_state(:i, :i + interval '24 hours'),"
            " command_request_window_state(:i, :i + interval '24 hours' + interval '1 millisecond')"),
            {"i": issued}).one()
    assert tuple(states) == ("valid", "request_clock_skew", "valid", "request_expired")


def test_the_admission_instant_is_the_insert_not_the_transaction_start(ledger):
    with ledger.engine.connect() as c:
        tx = c.begin()
        opened = c.execute(text("select clock_timestamp()")).scalar_one()
        late = uuid7(int((opened.timestamp() - 24 * 3600 + 0.15) * 1000))
        c.execute(text("select id from app_users where id = :a for share"), {"a": ledger.acct})
        time.sleep(0.35)
        with pytest.raises(Exception) as exc:
            c.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command,"
                           " hash_version, request_hash, result, completed_at) values ('load', 1, :a, :r, :cmd, 1, :h,"
                           " '{}'::jsonb, clock_timestamp())"), {"a": ledger.acct, "r": late, "cmd": CMD, "h": H})
        tx.rollback()
    assert sqlstate(exc.value) == "P4E01"
    with ledger.engine.begin() as c:
        opened = c.execute(text("select clock_timestamp()")).scalar_one()
        admitted = uuid7(int((opened.timestamp() - 24 * 3600 + 0.5) * 1000))
        claim = c.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id,"
                               " command, hash_version, request_hash) values ('load', 1, :a, :r, :cmd, 1, :h)"
                               " returning id, created_at, issued_at"),
                          {"a": ledger.acct, "r": admitted, "cmd": CMD, "h": H}).one()
        time.sleep(0.65)
        c.execute(text("update command_requests set result = '{}'::jsonb, completed_at = clock_timestamp()"
                       " where id = :i"), {"i": claim.id})
    completed = ledger.scalar("select completed_at from command_requests where id = :i", i=claim.id)
    assert claim.created_at <= claim.issued_at + timedelta(hours=24) < completed
    assert ledger.claim_err(admitted) == "P4E01"            # expired: refused before the replay lookup


# --------------------------------------------------------------------------------------------- retained outcomes
def _backdated_row(ledger, rid, issued_ms):
    for statement in ("alter table command_requests disable trigger trg_command_requests_stamp",
                      "insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, issued_at,"
                      " created_at, command, hash_version, request_hash, result, completed_at) values ('load', :l, :a,"
                      " :r, to_timestamp(:ms / 1000.0), to_timestamp(:ms / 1000.0), :cmd, 1, :h, '{\"n\": 5}'::jsonb,"
                      " now())",
                      "alter table command_requests enable trigger trg_command_requests_stamp"):
        with ledger.engine.begin() as c:
            c.execute(text(statement), {"l": LOAD_ID, "a": ledger.acct, "r": rid, "ms": issued_ms, "cmd": CMD, "h": H})


def test_retained_outcome_lookup_is_read_only_and_survives_expiry(ledger):
    rid = uuid7(ms_ago(30 * 3600))
    _backdated_row(ledger, rid, ms_ago(30 * 3600))
    before = ledger.scalar("select count(*) from command_requests")
    with ledger.engine.connect() as c:
        tx = c.begin()
        c.execute(text("set transaction read only"))
        found = tuple(c.execute(text("select * from command_request_lookup(:a, :r, :cmd, 'load', :l)"),
                                {"a": ledger.acct, "r": rid, "cmd": CMD, "l": LOAD_ID}).one())
        unknown = tuple(c.execute(text("select * from command_request_lookup(:a, :r, :cmd, 'load', :l)"),
                                  {"a": ledger.acct, "r": uuid7(), "cmd": CMD, "l": LOAD_ID}).one())
        tx.rollback()
    assert found == ("committed", {"n": 5}) and unknown == ("no_record", None)
    assert ledger.scalar("select count(*) from command_requests") == before
    assert ledger.claim_err(rid) == "P4E01"                      # expired: never re-runs
    assert ledger.close(rid)[0] == ("committed", {"n": 5})       # close returns the retained outcome


def test_ledger_rows_are_retained_indefinitely(ledger):
    _backdated_row(ledger, uuid7(ms_ago(8 * 86400)), ms_ago(8 * 86400))
    ledger.claim(uuid7())
    assert ledger.statement_err("delete from command_requests where account_id = :a", a=ledger.acct) == "23000"
    assert ledger.statement_err("delete from command_requests where created_at < now() - interval '7 days'"
                                " and account_id = :a", a=ledger.acct) == "23000"
    assert ledger.statement_err("truncate command_requests") in ("23000", "0A000")
    assert ledger.statement_err("truncate command_requests cascade") == "23000"


# ------------------------------------------------------------------------------------------------- claim and close
def test_close_records_closed_and_identity_checks_repeated_close(ledger):
    rid = uuid7()
    assert ledger.close(rid) == (("closed", {"closed": True}), None)
    assert ledger.close(rid) == (("already_closed", {"closed": True}), None)
    assert ledger.close(rid, command=OTHER_CMD)[1] == "P4E05"
    assert ledger.claim_err(rid) == "P4E06" and ledger.claim_err(rid, command=OTHER_CMD) == "P4E05"
    assert ledger.lookup(rid)[0][0] == "closed"
    old, far, ahead = ledger.close(uuid7(ms_ago(30 * 3600))), ledger.close(uuid7(ms_ago(30 * 86400))), \
        ledger.close(uuid7(ms_ago(-6 * 60)))
    assert old[0][0] == "closed" and far[0][0] == "closed" and ahead[1] == "P4E02"


@pytest.mark.parametrize("close_command, commit_original, expected", [
    (CMD, True, ("committed", {"n": 8})),
    (OTHER_CMD, True, "P4E05"),
    (CMD, False, ("closed", {"closed": True})),
])
def test_close_against_an_in_flight_original(ledger, close_command, commit_original, expected):
    rid = uuid7()
    conn, tx = ledger.open_original(rid)
    thread, out = ledger.run_waiting("m01_closer", ledger.close_in(rid, command=close_command))
    ledger.finish_original(conn, tx, rid, commit=commit_original)
    thread.join(30)
    assert out["waited"] and out["state"] == expected


def test_concurrent_duplicate_claims_execute_once(ledger):
    rid = uuid7()
    barrier = threading.Barrier(6)
    results, errors = [], []

    def worker():
        barrier.wait()
        try:
            results.append(ledger.claim(rid))
        except Exception as exc:  # noqa: BLE001
            errors.append(sqlstate(exc))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert errors == []
    assert sorted(r[0] for r in results) == ["claimed"] + ["replay"] * 5
    assert all(r[2] == {"n": 1} for r in results if r[0] == "replay")
    assert ledger.rows_for(rid) == 1


# ---------------------------------------------------------------------------------------------- atomic rollback
def test_a_failed_command_transaction_leaves_no_ledger_row(ledger):
    rid = uuid7()
    with ledger.engine.begin() as c:
        c.execute(text("create temporary table m01_business (request_id uuid) on commit preserve rows"))
    with pytest.raises(RuntimeError):
        with ledger.engine.begin() as c:
            ledger.claim_in(rid)(c)
            c.execute(text("insert into m01_business values (:r)"), {"r": rid})
            raise RuntimeError("business step failed")
    assert ledger.rows_for(rid) == 0
    assert ledger.claim(rid)[0] == "claimed"                     # the retry executes, once


# ------------------------------------------------------------------------------------------- isolation and waits
@pytest.mark.parametrize("level", ["repeatable read", "serializable"])
def test_only_read_committed_may_claim_or_close(ledger, level):
    for action in (ledger.claim_in, ledger.close_in):
        rid = uuid7()
        with ledger.engine.connect() as c:
            tx = c.begin()
            c.execute(text(f"set transaction isolation level {level}"))
            c.execute(text("select 1 from app_users limit 1"))
            with pytest.raises(Exception) as exc:
                action(rid)(c)
            tx.rollback()
        assert sqlstate(exc.value) == "P4E16"
        assert ledger.rows_for(rid) == 0


def test_duplicate_claim_and_close_against_an_uncommitted_original_end_by_the_default_timeout(ledger):
    for action, expected_after in ((ledger.claim_in, "replay"), (ledger.close_in, "committed")):
        rid = uuid7()
        conn, tx = ledger.open_original(rid)
        state, seconds = ledger.timed(action(rid))
        ledger.finish_original(conn, tx, rid, commit=True)
        after, _ = ledger.timed(action(rid))
        assert state == "55P03" and 4.5 <= seconds <= 7.5, (state, seconds)
        assert after[0] == expected_after and ledger.rows_for(rid) == 1


def test_a_caller_defined_timeout_governs_both_operations(ledger):
    rid = uuid7()
    conn, tx = ledger.open_original(rid)
    claim_state, claim_s = ledger.timed(ledger.claim_in(rid), caller_timeout="125ms")
    close_state, close_s = ledger.timed(ledger.close_in(rid), caller_timeout="125ms")
    ledger.finish_original(conn, tx, rid, commit=False)
    assert claim_state == close_state == "55P03" and claim_s < 0.6 and close_s < 0.6


@pytest.mark.parametrize("commit", [True, False])
def test_the_original_finishing_before_the_timeout_decides_the_waiters(ledger, commit):
    claim_rid, close_rid = uuid7(), uuid7()
    conn, tx = ledger.open_original(claim_rid)
    finisher = ledger.finish_original(conn, tx, claim_rid, commit=commit, after=0.3)
    claim_state, claim_s = ledger.timed(ledger.claim_in(claim_rid))
    finisher.join(10)
    conn, tx = ledger.open_original(close_rid)
    finisher = ledger.finish_original(conn, tx, close_rid, commit=commit, after=0.3)
    close_state, close_s = ledger.timed(ledger.close_in(close_rid))
    finisher.join(10)
    if commit:
        assert claim_state[0] == "replay" and claim_state[2] == {"n": 8} and 0.2 <= claim_s < 4.5
        assert close_state == ("committed", {"n": 8}) and 0.2 <= close_s < 4.5
    else:
        assert claim_state[0] == "claimed" and ledger.persisted(claim_rid) == ("command", {"n": 1})
        assert close_state == ("closed", {"closed": True}) and ledger.persisted(close_rid) == ("closed", {"closed": True})


def test_the_callers_lock_timeout_is_restored_on_success_refusal_and_timeout(ledger):
    seen = {}
    for caller in (None, "125ms"):
        with ledger.engine.connect() as c:
            tx = c.begin()
            if caller:
                c.execute(text(f"set local lock_timeout = '{caller}'"))
            ledger.claim_in(uuid7())(c)
            seen[f"claim {caller or '0'}"] = c.execute(text("show lock_timeout")).scalar_one()
            ledger.close_in(uuid7())(c)
            seen[f"close {caller or '0'}"] = c.execute(text("show lock_timeout")).scalar_one()
            tx.rollback()
    committed = uuid7()
    ledger.claim(committed)
    with ledger.engine.connect() as c:
        tx = c.begin()
        c.execute(text("savepoint s"))
        with pytest.raises(Exception) as refusal:
            ledger.claim_in(committed, command=OTHER_CMD)(c)
        c.execute(text("rollback to savepoint s"))
        seen["after refusal"] = c.execute(text("show lock_timeout")).scalar_one()
        tx.rollback()
    rid = uuid7()
    conn, otx = ledger.open_original(rid)
    with ledger.engine.connect() as c:
        tx = c.begin()
        c.execute(text("savepoint s"))
        with pytest.raises(Exception) as timeout:
            ledger.close_in(rid)(c)
        c.execute(text("rollback to savepoint s"))
        seen["after timeout"] = c.execute(text("show lock_timeout")).scalar_one()
        tx.rollback()
    ledger.finish_original(conn, otx, rid, commit=False)
    with ledger.engine.connect() as c:
        seen["next transaction"] = c.execute(text("show lock_timeout")).scalar_one()
    assert sqlstate(refusal.value) == "P4E05" and sqlstate(timeout.value) == "55P03"
    assert seen == {"claim 0": "0", "close 0": "0", "claim 125ms": "125ms", "close 125ms": "125ms",
                    "after refusal": "0", "after timeout": "0", "next transaction": "0"}


def test_a_timed_out_command_transaction_leaves_no_partial_changes(ledger):
    rid = uuid7()
    with ledger.engine.begin() as c:
        for table in ("m01_business", "m01_audit", "m01_outbox"):
            c.execute(text(f"create table if not exists {table} (id serial primary key, request_id uuid not null)"))
    try:
        conn, otx = ledger.open_original(rid)
        with ledger.engine.connect() as c:
            tx = c.begin()
            for table in ("m01_business", "m01_audit", "m01_outbox"):
                c.execute(text(f"insert into {table} (request_id) values (:r)"), {"r": rid})
            with pytest.raises(Exception) as exc:
                ledger.claim_in(rid)(c)
            tx.rollback()
        ledger.finish_original(conn, otx, rid, commit=False)
        assert sqlstate(exc.value) == "55P03"
        assert ledger.rows_for(rid) == 0
        assert [ledger.scalar(f"select count(*) from {t} where request_id = :r", r=rid)
                for t in ("m01_business", "m01_audit", "m01_outbox")] == [0, 0, 0]
    finally:
        with ledger.engine.begin() as c:
            c.execute(text("drop table if exists m01_business, m01_audit, m01_outbox"))
