"""M-01 (LC-01B.3A): recovery boundary, maintenance and reconciliation on disposable PostgreSQL.

Ported from the certified design validator (PR #42, revision 8.2, checks B
and C): close blocks and proves only after the latest boundary; exact boundary
equality; recording a boundary (authorization, server clock, append-only,
clock regression, maintenance isolation); authorized, audited resolution of
unknown outcomes; a supported in-place restore; the time rule; and claim and
close ordered after the ledger lock against concurrent boundary recording.
"""
from __future__ import annotations

import os
import time
from datetime import timedelta

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox.m01_support import (
    OTHER_CMD,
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
    handle = open_ledger(history_from="now() - interval '1 hour'")
    yield handle
    handle.cleanup()


def state(result):
    row, code = result
    return row[0] if row else code


# -------------------------------------------------------------------------------------------- boundary semantics
def test_exact_boundary_equality(ledger):
    exact = ledger.set_boundary("date_trunc('milliseconds', clock_timestamp()) - interval '10 seconds'")
    edge_ms = int(round(exact.timestamp() * 1000)) + 300_000
    at_edge, before_edge, past_edge = uuid7(edge_ms), uuid7(edge_ms - 1), uuid7(edge_ms + 1)
    with ledger.engine.connect() as c:
        classified = tuple(c.execute(text(
            "select command_request_before_boundary(:a), command_request_before_boundary(:b),"
            " command_request_before_boundary(:c)"), {"a": at_edge, "b": before_edge, "c": past_edge}).one())
    assert exact.microsecond % 1000 == 0 and classified == (False, True, False)
    assert state(ledger.lookup(at_edge)) == "no_record" and state(ledger.lookup(before_edge)) == "outcome_unknown"
    assert ledger.claim_err(before_edge) == "P4E07" and ledger.rows_for(before_edge) == 0
    assert ledger.claim_err(at_edge) is None and ledger.claim_err(past_edge) is None
    assert ledger.close(before_edge)[0] == ("outcome_unknown", {"closed": True, "outcome": "unknown"})
    assert ledger.claim_err(before_edge) == "P4E06"


def test_close_after_the_boundary_is_definitive(ledger):
    rid = ledger.after_boundary_id(10)
    assert state(ledger.lookup(rid)) == "no_record"
    assert ledger.close(rid)[0] == ("closed", {"closed": True})
    assert ledger.claim_err(rid) == "P4E06"


def test_a_surviving_row_from_before_the_boundary_still_replays(ledger):
    ledger.set_boundary("now() - interval '2 hours'")
    rid = uuid7(ms_ago(60))
    ledger.claim(rid)
    assert ledger.record(ledger.mgr)[1] is None
    assert ledger.claim(rid)[0] == "replay" and state(ledger.lookup(rid)) == "committed"


# --------------------------------------------------------------------------------------------- recording boundaries
def test_recording_a_boundary_is_authorized_server_stamped_and_append_only(ledger):
    assert ledger.record(ledger.acct)[1] == "P4E14"
    assert ledger.record(ledger.former)[1] == "P4E14"
    assert ledger.record(ledger.mgr, reason="ledger_created")[1] == "23514"
    assert ledger.record(ledger.mgr, note=" ")[1] == "23514"
    assert ledger.record(ledger.mgr, reason="whim")[1] == "23514"
    started = time.time()
    row, code = ledger.record(ledger.admin, reason="ledger_repair")
    assert code is None and abs(row[1].timestamp() - started) < 5 and row[2] == row[1] + timedelta(minutes=5)
    with ledger.engine.begin() as c:
        c.execute(text("insert into command_ledger_boundaries (recorded_at, reason, recorded_by, note) values"
                       " (now() - interval '30 days', 'restore', :m, 'backdated attempt')"), {"m": ledger.mgr})
    assert abs(ledger.latest_boundary().timestamp() - time.time()) < 5
    for statement in ("update command_ledger_boundaries set note = 'x'", "delete from command_ledger_boundaries",
                      "truncate command_ledger_boundaries"):
        assert ledger.statement_err(statement) == "23000", statement


@pytest.mark.parametrize("setup", [
    "insert into command_ledger_boundaries (recorded_at, reason, note) values"
    " (now() + interval '1 hour', 'ledger_created', 'clock ahead')",
    "insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, issued_at, created_at,"
    " command, kind, result, completed_at) values ('load', 1, :a, :r, now(), now() + interval '1 hour',"
    " 'dispatch.log_communication', 'closed', '{\"closed\": true}', now())",
])
def test_a_boundary_is_never_recorded_on_a_regressed_clock(ledger, setup):
    with ledger.engine.connect() as c:
        tx = c.begin()
        c.execute(text("set local session_replication_role = replica"))
        c.execute(text(setup), {"a": ledger.acct, "r": uuid7()})
        c.execute(text("set local session_replication_role = origin"))
        with pytest.raises(Exception) as exc:
            c.execute(text("select * from command_ledger_record_boundary(:o, 'restore', 'regressed')"),
                      {"o": ledger.mgr})
        tx.rollback()
    assert sqlstate(exc.value) == "P4E09"


def test_maintenance_isolation_refuses_a_boundary_while_a_governed_transaction_is_in_flight(ledger):
    in_flight = ledger.engine.connect()
    tx = in_flight.begin()
    ledger.claim_in(ledger.after_boundary_id(20), complete=False)(in_flight)
    with pytest.raises(Exception) as busy:
        with ledger.engine.begin() as c:
            c.execute(text("select * from command_ledger_record_boundary(:o, 'restore', 'busy')"), {"o": ledger.mgr})
    assert sqlstate(busy.value) == "55P03" and "maintenance_isolation_incomplete" in str(busy.value)
    pid = in_flight.execute(text("select pg_backend_pid()")).scalar_one()
    with ledger.engine.connect() as c:
        c.execute(text("select pg_terminate_backend(:p)"), {"p": pid})
        c.commit()
    try:
        in_flight.close()
    except Exception:  # noqa: BLE001 - the session was terminated on purpose
        pass
    time.sleep(0.2)
    assert ledger.record(ledger.mgr, note="after terminating the stale session")[1] is None


# --------------------------------------------------------------------------------------------- reconciliation
def test_only_an_active_manager_or_administrator_resolves_an_unknown_outcome_once(ledger):
    unknown = uuid7(ms_ago(60))
    ledger.set_boundary("now()")
    ledger.close(unknown)
    committed, closed = ledger.after_boundary_id(40), ledger.after_boundary_id(41)
    ledger.claim(committed)
    ledger.close(closed)
    assert ledger.resolve(ledger.acct, unknown, "not_executed") == "P4E14"
    assert ledger.resolve(ledger.former, unknown, "not_executed") == "P4E14"
    assert ledger.resolve(ledger.mgr, unknown, "not_executed", command=OTHER_CMD) == "P4E05"
    assert ledger.resolve(ledger.mgr, committed, "executed") == "P4E15"
    assert ledger.resolve(ledger.mgr, closed, "executed") == "P4E15"
    assert ledger.resolve(ledger.mgr, uuid7(ms_ago(90)), "executed") == "P4E15"
    assert ledger.resolve(ledger.mgr, unknown, "executed", evidence=" ") == "23514"
    assert ledger.resolve(ledger.mgr, unknown, "maybe") == "23514"
    first = ledger.resolve(ledger.mgr, unknown, "not_executed", evidence="driver confirmed no message")
    second = ledger.resolve(ledger.admin, unknown, "executed")
    assert (first[0], first[1]["resolution"]) == ("resolved", "not_executed")
    assert (second[0], second[1]["resolution"]) == ("already_resolved", "not_executed")
    assert ledger.statement_err("update command_request_resolutions set resolution = 'executed'") == "23000"
    assert ledger.statement_err("delete from command_request_resolutions") == "23000"
    assert ledger.claim_err(unknown) == "P4E06"
    assert state(ledger.lookup(unknown)) == "resolved" and state(ledger.close(unknown)) == "resolved"
    assert ledger.scalar("select r.resolved_by = :m and r.evidence = 'driver confirmed no message'"
                         " from command_request_resolutions r join command_requests cr on cr.id = r.ledger_id"
                         " where cr.request_id = :r", m=ledger.mgr, r=unknown)


# ------------------------------------------------------------------------------------------- supported restore
def _backup_in_place(ledger):
    with ledger.engine.begin() as c:
        c.execute(text("drop schema if exists m01_backup cascade; create schema m01_backup"))
        for table in ("command_ledger_boundaries", "command_requests", "command_request_resolutions"):
            c.execute(text(f"create table m01_backup.{table} as select * from {table}"))


def _restore_in_place(ledger):
    """A privileged in-place data restore into the same tables (triggers off), as section 4.12 step 3."""
    with ledger.engine.begin() as c:
        c.execute(text("set local session_replication_role = replica"))
        c.execute(text("truncate command_request_resolutions, command_requests, command_ledger_boundaries"))
        for table in ("command_ledger_boundaries", "command_requests", "command_request_resolutions"):
            c.execute(text(f"insert into {table} overriding system value select * from m01_backup.{table}"))
        c.execute(text("drop schema m01_backup cascade"))


def _ledger_snapshot(ledger):
    """The whole ledger outside this test's rows, so the in-place restore cannot disturb other data."""
    return ledger.scalar("select count(*) from command_requests where account_id <> all(:ids)", ids=ledger.accounts)


def test_supported_in_place_restore_never_concludes_non_execution_or_re_executes(ledger):
    others = _ledger_snapshot(ledger)
    kept, lost = ledger.after_boundary_id(60), ledger.after_boundary_id(61)
    ledger.claim(kept)
    _backup_in_place(ledger)
    ledger.claim(lost)                               # runs after the backup: lost by the restore
    _restore_in_place(ledger)                        # deployments, workers and scheduled jobs stopped
    assert ledger.record(ledger.mgr, note="in-place restore")[1] is None
    assert ledger.claim_err(lost) == "P4E07" and ledger.rows_for(lost) == 0
    assert state(ledger.lookup(lost)) == "outcome_unknown"
    assert state(ledger.close(lost)) == "outcome_unknown"
    assert ledger.claim(kept)[0] == "replay"
    resolved = ledger.resolve(ledger.mgr, lost, "executed", "message SID in provider log")
    assert resolved[0] == "resolved" and resolved[1]["resolution"] == "executed"
    assert ledger.claim_err(lost) == "P4E06"
    assert _ledger_snapshot(ledger) == others


def test_limit_an_ungoverned_restore_without_a_boundary_is_not_detected(ledger):
    """The documented limit (design section 4.12): unsupported, measured rather than claimed."""
    lost = ledger.after_boundary_id(50)
    _backup_in_place(ledger)
    ledger.claim(lost)
    _restore_in_place(ledger)
    assert state(ledger.close(lost)) == "closed"     # wrong, and documented as outside the guarantee


def test_a_re_created_ledger_boundary_blocks_ids_from_before_it(ledger):
    rid = uuid7(ms_ago(30))
    assert ledger.record(ledger.mgr, reason="rollback", note="re-created")[1] is None
    assert ledger.claim_err(rid) == "P4E07"
    assert state(ledger.close(rid)) == "outcome_unknown"


# ---------------------------------------------------------------------------------------------- time rule (SD7)
def test_every_id_admitted_before_a_boundary_is_classified_before_it(ledger):
    ledger.set_boundary("now() - interval '30 hours'")
    now_ms = int(time.time() * 1000)
    offsets = [-23 * 3600_000, -3600_000, -60_000, 0, 60_000, 240_000, 299_000, 299_900] + \
              [int.from_bytes(os.urandom(4), "big") % (23 * 3600_000 + 299_900) - 23 * 3600_000 for _ in range(32)]
    ran = [rid for rid in (uuid7(now_ms + off) for off in offsets) if ledger.claim_err(rid) is None]
    assert ledger.claim_err(uuid7(int(time.time() * 1000) + 302_000)) == "P4E02"
    row, code = ledger.record(ledger.mgr, note="time rule")
    with ledger.engine.connect() as c:
        classified = [c.execute(text("select command_request_before_boundary(:r)"), {"r": r}).scalar_one() for r in ran]
        after = c.execute(text("select command_request_before_boundary(:r)"),
                          {"r": uuid7(int(row[2].timestamp() * 1000) + 1)}).scalar_one()
    assert code is None and len(ran) == len(offsets) and all(classified) and after is False


# ------------------------------------------------------------------------------------------- boundary races
def test_a_boundary_committing_while_close_waits_governs_the_answer(ledger):
    rid = uuid7()
    conn, tx, _ = ledger.open_boundary()
    thread, out = ledger.run_waiting("m01_race_close", ledger.close_in(rid))
    tx.commit()
    conn.close()
    thread.join(30)
    assert out["waited"] and out["state"][0] == "outcome_unknown"
    assert ledger.persisted(rid) == ("closed", {"closed": True, "outcome": "unknown"})
    assert ledger.claim_err(rid) == "P4E06"


def test_close_before_a_boundary_and_no_boundary_while_a_close_is_open(ledger):
    rid = uuid7()
    held = ledger.engine.connect()
    tx = held.begin()
    first = ledger.close_in(rid)(held)
    started = time.time()
    refused = ledger.record(ledger.mgr, note="while a close is open")[1]
    refused_in = time.time() - started
    tx.commit()
    held.close()
    assert first[0] == "closed" and refused == "55P03" and refused_in < 1.0
    assert ledger.record(ledger.mgr, note="after the close")[1] is None
    assert ledger.persisted(rid) == ("closed", {"closed": True}) and state(ledger.lookup(rid)) == "closed"


def test_a_boundary_that_rolls_back_does_not_govern_the_waiting_close(ledger):
    before = ledger.boundary_count()
    rid = uuid7()
    conn, tx, _ = ledger.open_boundary()
    thread, out = ledger.run_waiting("m01_race_rollback", ledger.close_in(rid))
    tx.rollback()
    conn.close()
    thread.join(30)
    assert out["waited"] and out["state"][0] == "closed" and ledger.boundary_count() == before
    assert ledger.persisted(rid) == ("closed", {"closed": True})


def test_original_close_and_boundary_together(ledger):
    rid = uuid7()
    conn, tx = ledger.open_original(rid)
    assert ledger.record(ledger.mgr, note="original in flight")[1] == "55P03"
    thread, out = ledger.run_waiting("m01_race_key", ledger.close_in(rid))
    ledger.finish_original(conn, tx, rid, commit=True)
    thread.join(30)
    assert out["waited"] and out["state"] == ("committed", {"n": 8})

    rid = uuid7()
    bconn, btx, _ = ledger.open_boundary()
    claim_thread, claim_out = ledger.run_waiting("m01_race_claim", ledger.claim_in(rid))
    close_thread, close_out = ledger.run_waiting("m01_race_close2", ledger.close_in(rid))
    btx.commit()
    bconn.close()
    claim_thread.join(30)
    close_thread.join(30)
    executed = ledger.scalar("select count(*) from command_requests where request_id = :r and kind = 'command'", r=rid)
    assert claim_out["state"] in ("P4E07", "P4E06") and close_out["state"][0] == "outcome_unknown"
    assert executed == 0 and ledger.persisted(rid) == ("closed", {"closed": True, "outcome": "unknown"})


def test_exact_equality_holds_across_the_race(ledger):
    conn, tx, row = ledger.open_boundary()
    edge_ms = int(row[2].timestamp() * 1000)
    if edge_ms / 1000 < row[2].timestamp():
        edge_ms += 1
    at_edge, before_edge = uuid7(edge_ms), uuid7(edge_ms - 1)
    at_thread, at_out = ledger.run_waiting("m01_edge_at", ledger.close_in(at_edge))
    before_thread, before_out = ledger.run_waiting("m01_edge_before", ledger.close_in(before_edge))
    tx.commit()
    conn.close()
    at_thread.join(30)
    before_thread.join(30)
    assert at_out["state"][0] == "closed" and before_out["state"][0] == "outcome_unknown"
    assert ledger.persisted(at_edge) == ("closed", {"closed": True})
    assert ledger.persisted(before_edge) == ("closed", {"closed": True, "outcome": "unknown"})


def test_a_boundary_committing_while_a_claim_waits_refuses_the_claim(ledger):
    rid = uuid7()
    conn, tx, _ = ledger.open_boundary()
    thread, out = ledger.run_waiting("m01_race_claim_only", ledger.claim_in(rid))
    tx.commit()
    conn.close()
    thread.join(30)
    assert out["waited"] and out["state"] == "P4E07" and ledger.rows_for(rid) == 0
    assert ledger.claim_err(rid) == "P4E07"


def test_a_boundary_left_open_bounds_a_waiting_close_to_the_timeout(ledger):
    conn, tx, _ = ledger.open_boundary()
    try:
        thread, out = ledger.run_waiting("m01_bounded", ledger.close_in(uuid7()))
        thread.join(30)
        strict_state, strict_s = ledger.timed(ledger.close_in(uuid7()), caller_timeout="1s")
    finally:
        tx.rollback()
        conn.close()
    assert out["state"] == "55P03" and 4.5 <= out["seconds"] <= 7.5
    assert strict_state == "55P03" and strict_s < 2.5


def test_lookup_never_waits_and_is_never_definitive_during_a_boundary(ledger):
    rid = uuid7()
    conn, tx, _ = ledger.open_boundary()
    started = time.time()
    during = state(ledger.lookup(rid))
    during_s = time.time() - started
    tx.commit()
    conn.close()
    assert during == "no_record" and during_s < 1.0
    assert state(ledger.lookup(rid)) == "outcome_unknown" and ledger.rows_for(rid) == 0


def test_boundaries_and_resolutions_are_retained(ledger):
    unknown = uuid7(ms_ago(60))
    ledger.set_boundary("now()")
    ledger.close(unknown)
    assert ledger.resolve(ledger.mgr, unknown, "executed")[0] == "resolved"   # a row for the row-level guard
    assert [ledger.statement_err("delete from command_ledger_boundaries"),
            ledger.statement_err("delete from command_request_resolutions"),
            ledger.statement_err("truncate command_request_resolutions")] == ["23000", "23000", "23000"]
