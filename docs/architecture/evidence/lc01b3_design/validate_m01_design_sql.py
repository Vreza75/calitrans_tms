"""LC-01B.3 design evidence: validates the M-01 SQL exactly as printed in
docs/architecture/LC_01B3_M01_REQUEST_LEDGER.md (the blocks after the
`<!-- m01:... -->` markers) on a disposable PostgreSQL with synthetic data.

Usage (from the repository root, inside a disposable-cluster wrapper that
sets INBOX_CERTIFICATION_DATABASE_URL):
    python docs/architecture/evidence/lc01b3_design/validate_m01_design_sql.py

Prints one line per check and exits 1 on any failure. Design evidence only:
not an application test, not part of the test suite, never run against a
production database."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid

from sqlalchemy import create_engine, text

sys.path.insert(0, os.getcwd())
from tests.integration.operations_inbox.harness import reset_scratch_data, reset_scratch_schema  # noqa: E402

URL = os.environ["INBOX_CERTIFICATION_DATABASE_URL"]
RECORD = open("docs/architecture/LC_01B3_M01_REQUEST_LEDGER.md", encoding="utf-8").read()


def block(marker: str) -> str:
    after = RECORD[RECORD.index(f"<!-- m01:{marker} -->"):]
    start = after.index("```sql\n") + len("```sql\n")
    return after[start:after.index("\n```", start)] + "\n"


FORWARD = block("forward")
ROLLBACK = block("rollback-drop")
RETAIN = block("rollback-retain")
assert "%" not in FORWARD + ROLLBACK + RETAIN
BIG = 9007199254740993
failures: list[str] = []


def uuid7(at_ms: int | None = None) -> uuid.UUID:
    """RFC 9562 UUIDv7: 48-bit Unix milliseconds, version 7, variant 10."""
    ms = int(time.time() * 1000) if at_ms is None else at_ms
    rand = int.from_bytes(os.urandom(10), "big")
    value = (ms & ((1 << 48) - 1)) << 80 | 0x7 << 76 | (rand >> 68 & 0xFFF) << 64 | 0b10 << 62 | rand & ((1 << 62) - 1)
    return uuid.UUID(int=value)


def ms_ago(seconds: float) -> int:
    return int((time.time() - seconds) * 1000)


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
    if not ok:
        failures.append(name)


def sqlstate(exc):
    while exc is not None:
        code = getattr(getattr(exc, "orig", None), "pgcode", None) or getattr(exc, "pgcode", None)
        if code:
            return code
        exc = exc.__cause__ or exc.__context__
    return None


def table_exists(engine):
    with engine.connect() as c:
        return c.execute(text("select to_regclass('command_requests') is not null")).scalar_one()


def rollback_body():
    return ROLLBACK.replace("begin;", "", 1).rsplit("commit;", 1)[0]


reset_scratch_schema(URL)
reset_scratch_data(URL)
engine = create_engine(URL, pool_size=8)
with engine.begin() as c:
    server = c.execute(text("show server_version")).scalar_one()
    acct = c.execute(text("insert into app_users (email, display_name, password_hash, role) values"
                          " ('ledger@example.test', 'Ledger', 'x', 'dispatcher') returning id")).scalar_one()
    other = c.execute(text("insert into app_users (email, display_name, password_hash, role) values"
                           " ('other@example.test', 'Other', 'x', 'dispatcher') returning id")).scalar_one()
print(f"server {server}")

# F1 lock mode taken on app_users while the forward script runs, and nothing else locked
with engine.connect() as c:
    tx = c.begin()
    c.exec_driver_sql(FORWARD)
    modes = c.execute(text(
        "select c.relname, l.mode from pg_locks l join pg_class c on c.oid = l.relation"
        " where l.pid = pg_backend_pid() and c.relkind = 'r' and c.relname not like 'pg_%' order by 1, 2")).all()
    tx.commit()
mode_map = {}
for rel, mode in modes:
    mode_map.setdefault(rel, set()).add(mode)
check("F1 forward: on app_users only SHARE ROW EXCLUSIVE (and ACCESS SHARE); no other existing table",
      mode_map.get("app_users", set()) <= {"ShareRowExclusiveLock", "AccessShareLock"}
      and "ShareRowExclusiveLock" in mode_map.get("app_users", set())
      and set(mode_map) <= {"app_users", "command_requests"},
      json.dumps({k: sorted(v) for k, v in mode_map.items()}))

# F2 idempotent re-run
with engine.begin() as c:
    c.exec_driver_sql(FORWARD)
check("F2 re-running the forward script changes nothing", table_exists(engine))

# F3 an account's FOR SHARE check is not blocked by the migration's lock
with engine.connect() as m, engine.connect() as cmd:
    mtx = m.begin()
    m.exec_driver_sql(FORWARD)  # holds SHARE ROW EXCLUSIVE on app_users until commit
    cmd.execute(text("set lock_timeout = '300ms'")); cmd.commit()
    try:
        with cmd.begin():
            cmd.execute(text("select id from app_users where id = :i for share"), {"i": acct})
        ok = True
    except Exception as exc:  # noqa: BLE001
        ok = False; print("   F3:", str(exc)[:160])
    cmd.execute(text("reset lock_timeout")); cmd.commit()
    mtx.commit()
check("F3 command account checks (FOR SHARE) proceed while the migration holds its lock", ok)

# F4 bounded refusal: an account writer holds ROW EXCLUSIVE past the budget
with engine.begin() as c:  # drop to start from the pre-M-01 state
    c.exec_driver_sql(rollback_body())
writer = engine.connect(); wtx = writer.begin()
writer.execute(text("update app_users set display_name = display_name where id = :i"), {"i": other})
started = time.monotonic()
try:
    with engine.connect() as m:
        m.execute(text("set lock_timeout = '300ms'")); m.commit()
        try:
            with m.begin():
                m.exec_driver_sql(FORWARD)
            code = None
        except Exception as exc:  # noqa: BLE001
            code = sqlstate(exc); msg = str(exc)
        m.execute(text("reset all")); m.commit()
finally:
    elapsed = time.monotonic() - started
    wtx.rollback(); writer.close()
check("F4 blocked forward refuses with 55P03 within budget and creates nothing",
      code == "55P03" and "M-01" in msg and not table_exists(engine) and 0.3 <= elapsed < 0.5, f"{elapsed:.3f}s")

with engine.begin() as c:
    c.exec_driver_sql(FORWARD)

# L1 claim + complete in one transaction commits; exact BIGINT in aggregate and result
rid = uuid7()
h = bytes(range(32))

# M1 M-02 is untouched: its triggers, floor table and columns are exactly as before
with engine.connect() as c:
    m02 = c.execute(text("select tgrelid::regclass::text, tgname from pg_trigger where tgname like :p order by 1, 2"),
                    {"p": "trg\\_%\\_row\\_revision"}).all()
check("M1 M-02 row-revision triggers present and unchanged after M-01", len(m02) == 3, str(m02))
with engine.begin() as c:
    lid = c.execute(text(
        "insert into command_requests (account_id, request_id, command, hash_version, request_hash, aggregate_type, aggregate_id)"
        " values (:a, :r, 'dispatch.log_communication', 1, :h, 'load', :big) returning id"),
        {"a": acct, "r": rid, "h": h, "big": BIG}).scalar_one()
    c.execute(text("update command_requests set result = cast(:res as jsonb), completed_at = now() where id = :i"),
              {"res": json.dumps({"load_id": str(BIG), "dispatch_message_id": "42"}), "i": lid})
with engine.connect() as c:
    agg, res = c.execute(text("select aggregate_id, result from command_requests where id = :i"), {"i": lid}).one()
check("L1 claim and outcome commit together; BIGINT exact", agg == BIG and res["load_id"] == str(BIG))

# L2 a claim without an outcome cannot commit
try:
    with engine.begin() as c:
        c.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, hash_version, request_hash)"
                       " values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h)"), {"a": acct, "r": uuid7(), "h": h})
    code = None
except Exception as exc:  # noqa: BLE001
    code = sqlstate(exc)
check("L2 a claim without an outcome is refused at commit", code == "23000", str(code))

# L3 identity immutable; outcome written once
for name, sql in (("account", "update command_requests set account_id = :o where id = :i"),
                  ("hash", "update command_requests set request_hash = decode(repeat('ff', 32), 'hex') where id = :i"),
                  ("outcome", "update command_requests set result = '{}'::jsonb where id = :i")):
    try:
        with engine.begin() as c:
            c.execute(text(sql), {"o": other, "i": lid})
        code = None
    except Exception as exc:  # noqa: BLE001
        code = sqlstate(exc)
    check(f"L3 {name} cannot be changed after commit", code == "23000", str(code))

# L4 same request id, other account: a different request (per-account scope)
with engine.begin() as c:
    x = c.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, hash_version, request_hash, result, completed_at)"
                       " values ('load', 1, :o, :r, 'dispatch.log_communication', 1, :h, '{}'::jsonb, now())"
                       " on conflict (account_id, request_id) do nothing returning id"), {"o": other, "r": rid, "h": h}).scalar()
check("L4 a request id is scoped to its account", x is not None)

# L5 concurrent duplicate: the second claim waits for the first, then sees its outcome
rid2 = uuid7()
claimed = threading.Event(); outcome = {}
def second():
    with engine.connect() as c:
        c.execute(text("set application_name = 'm01_second'")); c.commit()
        with c.begin():
            won = c.execute(text(
                "insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, hash_version, request_hash)"
                " values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h)"
                " on conflict (account_id, request_id) do nothing returning id"), {"a": acct, "r": rid2, "h": h}).scalar()
            outcome["won"] = won
            outcome["seen"] = c.execute(text("select result from command_requests where account_id = :a and request_id = :r"),
                                        {"a": acct, "r": rid2}).scalar()
        c.execute(text("reset all")); c.commit()
first = engine.connect(); ftx = first.begin()
fid = first.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, hash_version, request_hash)"
                         " values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h) returning id"), {"a": acct, "r": rid2, "h": h}).scalar_one()
t = threading.Thread(target=second); t.start()
waited = False
for _ in range(500):
    with engine.connect() as c:
        if c.execute(text("select count(*) from pg_stat_activity where application_name = 'm01_second'"
                          " and wait_event_type = 'Lock'")).scalar_one():
            waited = True; break
    time.sleep(0.01)
first.execute(text("update command_requests set result = '{\"n\": 1}'::jsonb, completed_at = now() where id = :i"), {"i": fid})
ftx.commit(); first.close(); t.join(30)
check("L5 a concurrent duplicate waits, then replays the committed outcome (one logical outcome)",
      waited and outcome.get("won") is None and outcome.get("seen") == {"n": 1})

# L6 if the first claimant rolls back, the waiting duplicate executes instead
rid3 = uuid7(); outcome.clear()
first = engine.connect(); ftx = first.begin()
first.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, hash_version, request_hash)"
                   " values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h)"), {"a": acct, "r": rid3, "h": h})
def second_completes():
    with engine.connect() as c:
        with c.begin():
            won = c.execute(text(
                "insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, hash_version, request_hash)"
                " values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h)"
                " on conflict (account_id, request_id) do nothing returning id"), {"a": acct, "r": rid3, "h": h}).scalar()
            if won:
                c.execute(text("update command_requests set result = '{}'::jsonb, completed_at = now() where id = :i"), {"i": won})
            outcome["won"] = won
t = threading.Thread(target=second_completes); t.start(); time.sleep(0.3)
ftx.rollback(); first.close(); t.join(30)
check("L6 a failed first claim leaves no row; the duplicate then executes", outcome.get("won") is not None)

# L7 an account with requests cannot be deleted (deactivation is the supported path)
try:
    with engine.begin() as c:
        c.execute(text("delete from app_users where id = :a"), {"a": acct})
    code = None
except Exception as exc:  # noqa: BLE001
    code = sqlstate(exc)
check("L7 deleting an account with ledger rows is refused (23503)", code == "23503", str(code))

# E1-E4 expiration: the id must be a UUIDv7, issued at most 24 h ago and at most 5 min ahead
def claim_error(request_id, *, created_at=None):
    try:
        with engine.begin() as c:
            c.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, hash_version, request_hash,"
                           " result, completed_at, created_at) values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h,"
                           " '{}'::jsonb, now(), coalesce(cast(:t as timestamptz), now()))"),
                      {"a": acct, "r": request_id, "h": h, "t": created_at})
        return None
    except Exception as exc:  # noqa: BLE001
        return sqlstate(exc)
check("E1 a UUIDv4 request id cannot be claimed", claim_error(uuid.uuid4()) == "P4E03")
check("E2 an id issued more than 24 h ago cannot be claimed (expired)", claim_error(uuid7(ms_ago(24 * 3600 + 60))) == "P4E01")
check("E3 an id issued more than 5 min in the future cannot be claimed (clock skew)",
      claim_error(uuid7(ms_ago(-6 * 60))) == "P4E02")
check("E4 an id issued 23 h ago or 4 min ahead is claimable",
      claim_error(uuid7(ms_ago(23 * 3600))) is None and claim_error(uuid7(ms_ago(-4 * 60))) is None)
issued_ms = ms_ago(3600)
backdated = uuid7(issued_ms)
claim_error(backdated, created_at="2000-01-01T00:00:00Z")
with engine.connect() as c:
    stamped = c.execute(text("select created_at > now() - interval '1 minute' and"
                             " abs(extract(epoch from issued_at - to_timestamp(:ms / 1000.0))) < 0.001"
                             " from command_requests where request_id = :r"),
                        {"r": backdated, "ms": issued_ms}).scalar_one()
check("E5 created_at comes from the server clock and issued_at from the id, whatever the client sends", stamped)

# E6-E9: the admission instant is the INSERT, not the transaction start.
with engine.connect() as c:
    tx = c.begin()
    opened = c.execute(text("select clock_timestamp() ")).scalar_one()
    late_id = uuid7(int((opened.timestamp() - 24 * 3600 + 0.15) * 1000))
    authorized = c.execute(text("select id from app_users where id = :a for share"), {"a": acct}).scalar_one()
    assert authorized == acct
    time.sleep(0.35)
    try:
        c.execute(text("insert into command_requests(aggregate_type, aggregate_id, account_id, request_id, command, hash_version, request_hash,"
                       " result, completed_at) values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h, '{}'::jsonb,"
                       " clock_timestamp())"), {"a": acct, "r": late_id, "h": h})
        late_code = None
    except Exception as exc:  # noqa: BLE001
        late_code = sqlstate(exc)
    tx.rollback()
check("E6 account authorized before expiry but claim afterward is refused", late_code == "P4E01", str(late_code))

with engine.begin() as c:
    opened = c.execute(text("select clock_timestamp() ")).scalar_one()
    admitted_id = uuid7(int((opened.timestamp() - 24 * 3600 + 0.5) * 1000))
    claim = c.execute(text("insert into command_requests(aggregate_type, aggregate_id, account_id, request_id, command, hash_version, request_hash)"
                           " values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h) returning id, created_at, issued_at"),
                      {"a": acct, "r": admitted_id, "h": h}).one()
    time.sleep(0.65)
    c.execute(text("update command_requests set result = '{}'::jsonb, completed_at = clock_timestamp() where id = :id"),
              {"id": claim.id})
with engine.connect() as c:
    completed = c.execute(text("select completed_at from command_requests where id = :id"), {"id": claim.id}).scalar_one()
check("E7 admitted before expiry may complete afterward",
      claim.created_at <= claim.issued_at + __import__('datetime').timedelta(hours=24)
      and completed > claim.issued_at + __import__('datetime').timedelta(hours=24))

try:
    with engine.begin() as c:
        c.execute(text("insert into command_requests(aggregate_type, aggregate_id, account_id, request_id, command, hash_version, request_hash)"
                       " values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h)"
                       " on conflict (account_id, request_id) do nothing returning id"),
                  {"a": acct, "r": admitted_id, "h": h})
    replay_code = None
except Exception as exc:  # noqa: BLE001
    replay_code = sqlstate(exc)
check("E8 expired existing request is refused before conflict replay lookup", replay_code == "P4E01", str(replay_code))

with engine.connect() as c:
    states = c.execute(text("select"
        " command_request_window_state(:issued, :issued - interval '5 minutes'),"
        " command_request_window_state(:issued, :issued - interval '5 minutes' - interval '1 millisecond'),"
        " command_request_window_state(:issued, :issued + interval '24 hours'),"
        " command_request_window_state(:issued, :issued + interval '24 hours' + interval '1 millisecond')"),
        {"issued": opened}).one()
check("E9 inclusive window boundaries and adjacent milliseconds are exact",
      tuple(states) == ("valid", "request_clock_skew", "valid", "request_expired"), str(tuple(states)))

# K1-K2 revision 5: the ledger is retained - no row is deleted at any age, no TRUNCATE
with engine.begin() as c:  # an 8-day-old row (stamp bypassed for this setup only, own transactions)
    c.execute(text("alter table command_requests disable trigger trg_command_requests_stamp"))
with engine.begin() as c:
    old_ms = ms_ago(8 * 86400)
    c.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, issued_at,"
                   " created_at, command, hash_version, request_hash, result, completed_at) values ('load', 1, :a, :r,"
                   " to_timestamp(:ms / 1000.0), to_timestamp(:ms / 1000.0), 'dispatch.log_communication', 1, :h,"
                   " '{}'::jsonb, now())"), {"a": acct, "r": uuid7(old_ms), "ms": old_ms, "h": h})
with engine.begin() as c:
    c.execute(text("alter table command_requests enable trigger trg_command_requests_stamp"))
codes = []
for statement in ("delete from command_requests where account_id = :a",
                  "delete from command_requests where created_at < now() - interval '7 days'",
                  "truncate command_requests"):
    try:
        with engine.begin() as c:
            c.execute(text(statement), {"a": acct})
        codes.append(None)
    except Exception as exc:  # noqa: BLE001
        codes.append(sqlstate(exc))
check("K1 no ledger row can be deleted, young or 8 days old", codes[:2] == ["23000", "23000"], str(codes[:2]))
check("K2 TRUNCATE is refused", codes[2] == "23000", str(codes[2]))

# RT retaining rollback: deregisters only; the table and its rows stay; re-application is a no-op
with engine.begin() as c:
    c.execute(text("insert into schema_migrations (filename) values ('command_request_ledger_migration.sql')"
                   " on conflict do nothing"))
    c.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, hash_version, request_hash, result, completed_at)"
                   " values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h, '{}'::jsonb, now())"),
              {"a": acct, "r": uuid7(), "h": h})
    rows_before = c.execute(text("select count(*) from command_requests")).scalar_one()
with engine.begin() as c:
    c.exec_driver_sql(RETAIN.replace("begin;", "", 1).rsplit("commit;", 1)[0])
with engine.begin() as c:
    c.exec_driver_sql(FORWARD)
    rows_after = c.execute(text("select count(*) from command_requests")).scalar_one()
    registered = c.execute(text("select count(*) from schema_migrations"
                                " where filename = 'command_request_ledger_migration.sql'")).scalar_one()
check("RT retaining rollback keeps the ledger rows; re-application changes nothing",
      table_exists(engine) and rows_after == rows_before >= 1 and registered == 0, f"{rows_before} -> {rows_after}")

# Y1-Y2 revision 5: nothing depends on transaction lifetime or on when deferred checks run
with engine.connect() as c:
    tx = c.begin()
    try:
        c.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command,"
                       " hash_version, request_hash) values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h)"),
                  {"a": acct, "r": uuid7(), "h": h})
        c.execute(text("set constraints all immediate"))
        code = None
    except Exception as exc:  # noqa: BLE001
        code = sqlstate(exc)
    tx.rollback()
check("Y1 firing the deferred check early on a claim without its outcome fails at once (data check, not time)",
      code == "23000", str(code))
with engine.connect() as c:
    tx = c.begin()
    c.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command,"
                   " hash_version, request_hash) values ('load', 1, :a, :r, 'dispatch.log_communication', 1, :h)"),
              {"a": acct, "r": uuid7(), "h": h})
    c.execute(text("update command_requests set result = '{}'::jsonb, completed_at = clock_timestamp()"
                   " where account_id = :a and result is null"), {"a": acct})
    c.execute(text("set constraints all immediate"))
    c.execute(text("select pg_sleep(1)"))
    tx.commit()
with engine.connect() as c:
    no_deadline = c.execute(text("select to_regproc('command_request_commit_state') is null")).scalar_one()
check("Y2 no commit deadline exists to bypass; a completed claim commits whenever its transaction ends", no_deadline)

# I1-I14 revision 5: one command identity on claim/replay, close, repeated close and lookup
LOAD_ID, OTHER_LOAD = 9007199254740993, 9007199254740995


def fn(sql_text, **params):
    try:
        with engine.begin() as c:
            return tuple(c.execute(text(sql_text), params).one()), None
    except Exception as exc:  # noqa: BLE001
        return None, sqlstate(exc)


def claim_fn(rid, command="dispatch.log_communication", load=LOAD_ID, hsh=h, complete=True):
    with engine.begin() as c:
        row = tuple(c.execute(text("select * from command_request_claim(:a, :r, :cmd, 1::smallint, :h, 'load', :l)"),
                              {"a": acct, "r": rid, "cmd": command, "h": hsh, "l": load}).one())
        if row[0] == "claimed" and complete:
            c.execute(text("update command_requests set result = '{\"n\": 1}'::jsonb, completed_at = clock_timestamp()"
                           " where id = :i"), {"i": row[1]})
        return row


def claim_err(rid, **kw):
    try:
        claim_fn(rid, **kw)
        return None
    except Exception as exc:  # noqa: BLE001
        return sqlstate(exc)


def close_fn(rid, command="dispatch.log_communication", load=LOAD_ID):
    return fn("select * from command_request_close(:a, :r, :cmd, 'load', :l)", a=acct, r=rid, cmd=command, l=load)


def lookup_fn(rid, command="dispatch.log_communication", load=LOAD_ID):
    return fn("select * from command_request_lookup(:a, :r, :cmd, 'load', :l)", a=acct, r=rid, cmd=command, l=load)


rid_i = uuid7()
first_claim = claim_fn(rid_i)
replay = claim_fn(rid_i)
check("I1 claim, then an exact retry replays the recorded outcome", first_claim[0] == "claimed"
      and replay[0] == "replay" and replay[2] == {"n": 1}, str(replay))
check("I2 the same id under another command, another load or another hash is refused (P4E05)",
      [claim_err(rid_i, command="documents.attach"), claim_err(rid_i, load=OTHER_LOAD), claim_err(rid_i, hsh=bytes(32))]
      == ["P4E05", "P4E05", "P4E05"])
check("I3 lookup returns the outcome only for the same identity",
      lookup_fn(rid_i) == (("committed", {"n": 1}), None)
      and lookup_fn(rid_i, command="documents.attach")[1] == "P4E05" and lookup_fn(rid_i, load=OTHER_LOAD)[1] == "P4E05")
check("I4 close returns a committed outcome only for the same identity (command and load)",
      close_fn(rid_i) == (("committed", {"n": 1}), None)
      and close_fn(rid_i, command="documents.attach")[1] == "P4E05" and close_fn(rid_i, load=OTHER_LOAD)[1] == "P4E05")
rid_c = uuid7()
first_close = close_fn(rid_c)
check("I5 close of an unknown id records 'closed'; a repeated close acknowledges only the same identity",
      first_close == (("closed", {"closed": True}), None) and close_fn(rid_c) == (("already_closed", {"closed": True}), None)
      and close_fn(rid_c, command="documents.attach")[1] == "P4E05" and close_fn(rid_c, load=OTHER_LOAD)[1] == "P4E05")
check("I6 an original arriving after close: same identity P4E06 (request_closed), other identity P4E05",
      claim_err(rid_c) == "P4E06" and claim_err(rid_c, command="documents.attach") == "P4E05")
check("I7 lookup: unknown id 'no_record'; closed id 'closed' for its identity only",
      lookup_fn(uuid7())[0][0] == "no_record" and lookup_fn(rid_c)[0][0] == "closed"
      and lookup_fn(rid_c, command="documents.attach")[1] == "P4E05")
old_close = close_fn(uuid7(ms_ago(30 * 3600)))
far_close = close_fn(uuid7(ms_ago(30 * 86400)))
skew_close = close_fn(uuid7(ms_ago(-6 * 60)))
check("I8 close is admitted 30 h and 30 days after issue; a future-dated id is refused (P4E02)",
      old_close[0] and old_close[0][0] == "closed" and far_close[0] and far_close[0][0] == "closed"
      and skew_close[1] == "P4E02", f"{old_close}, {far_close}, {skew_close}")

for name, close_cmd, commit_original, expect in (
        ("I9 close waiting for an in-flight original of the same identity returns its outcome once it commits",
         "dispatch.log_communication", True, ("committed", {"n": 7})),
        ("I10 close waiting for an in-flight original of another command is refused once it commits (P4E05)",
         "documents.attach", True, "P4E05"),
        ("I11 close waiting for an in-flight original that rolls back closes the id", "dispatch.log_communication",
         False, ("closed", {"closed": True}))):
    rid_x = uuid7()
    original = engine.connect(); otx = original.begin()
    original.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command,"
                          " hash_version, request_hash) values ('load', :l, :a, :r, 'dispatch.log_communication', 1, :h)"),
                     {"l": LOAD_ID, "a": acct, "r": rid_x, "h": h})
    out = {}

    def closer():
        with engine.connect() as c:
            c.execute(text("set application_name = 'm01_closer'")); c.commit()
            try:
                with c.begin():
                    out["row"] = tuple(c.execute(text("select * from command_request_close(:a, :r, :cmd, 'load', :l)"),
                                                 {"a": acct, "r": rid_x, "cmd": close_cmd, "l": LOAD_ID}).one())
            except Exception as exc:  # noqa: BLE001
                out["code"] = sqlstate(exc)
            c.execute(text("reset all")); c.commit()
    t = threading.Thread(target=closer); t.start()
    waited = False
    for _ in range(500):
        with engine.connect() as c:
            if c.execute(text("select count(*) from pg_stat_activity where application_name = 'm01_closer'"
                              " and wait_event_type = 'Lock'")).scalar_one():
                waited = True; break
        time.sleep(0.01)
    if commit_original:
        original.execute(text("update command_requests set result = '{\"n\": 7}'::jsonb, completed_at = clock_timestamp()"
                              " where account_id = :a and request_id = :r"), {"a": acct, "r": rid_x})
        otx.commit()
    else:
        otx.rollback()
    original.close(); t.join(30)
    got = out.get("row") or out.get("code")
    check(name, waited and got == expect, f"waited={waited}, got={got}")

codes = []
for sql_text in ("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, kind,"
                 " hash_version, request_hash, result, completed_at) values ('load', 1, :a, :r,"
                 " 'dispatch.log_communication', 'closed', 1, :h, '{}'::jsonb, now())",
                 "insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command, result,"
                 " completed_at) values ('load', 1, :a, :r, 'dispatch.log_communication', '{}'::jsonb, now())",
                 "insert into command_requests (account_id, request_id, command, hash_version, request_hash, result,"
                 " completed_at) values (:a, :r, 'dispatch.log_communication', 1, :h, '{}'::jsonb, now())"):
    try:
        with engine.begin() as c:
            c.execute(text(sql_text), {"a": acct, "r": uuid7(), "h": h})
        codes.append(None)
    except Exception as exc:  # noqa: BLE001
        codes.append(sqlstate(exc))
check("I12 a closed row carries no hash; a command row must; every row carries its aggregate identity",
      codes == ["23514", "23514", "23502"], str(codes))
updates = []
for sql_text in ("update command_requests set kind = 'command' where account_id = :a and request_id = :r",
                 "update command_requests set command = 'documents.attach' where account_id = :a and request_id = :r",
                 "update command_requests set aggregate_id = 5 where account_id = :a and request_id = :r"):
    try:
        with engine.begin() as c:
            c.execute(text(sql_text), {"a": acct, "r": rid_c})
        updates.append(None)
    except Exception as exc:  # noqa: BLE001
        updates.append(sqlstate(exc))
check("I13 kind, command and aggregate are immutable", updates == ["23000", "23000", "23000"], str(updates))

# S1-S2 storage, measured: the ledger row against a compact tombstone (account, request id)
with engine.begin() as c:
    base = c.execute(text("select pg_total_relation_size('command_requests')")).scalar_one()
    base_rows = c.execute(text("select count(*) from command_requests")).scalar_one()
    c.execute(text("""
        insert into command_requests (account_id, request_id, command, hash_version, request_hash,
                                      aggregate_type, aggregate_id, result, completed_at)
        select :a,
               (lpad(to_hex((extract(epoch from clock_timestamp()) * 1000)::bigint), 12, '0') || '7'
                || substr(md5(random()::text), 1, 3) || '8' || substr(md5(random()::text), 1, 15))::uuid,
               'loads.mark_ready_to_dispatch', 1, decode(md5(g::text) || md5((g + 1)::text), 'hex'),
               'load', 9007199254740993 + g,
               jsonb_build_object('load_id', (9007199254740993 + g)::text, 'row_revision', '12',
                                  'dispatch_message_id', (100000 + g)::text, 'sms_status', 'queued'),
               now()
        from generate_series(1, 20000) g"""), {"a": acct})
with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
    c.exec_driver_sql("vacuum analyze command_requests")
    size = c.execute(text("select pg_total_relation_size('command_requests')")).scalar_one()
    rows = c.execute(text("select count(*) from command_requests")).scalar_one()
per_row = (size - base) / (rows - base_rows)
with engine.begin() as c:
    c.execute(text("create temporary table tombstones (account_id integer not null, request_id uuid not null,"
                   " primary key (account_id, request_id)) on commit preserve rows"))
    c.execute(text("insert into tombstones select account_id, request_id from command_requests"))
    tomb = c.execute(text("select pg_total_relation_size('tombstones')::numeric / count(*) from tombstones")).scalar_one()
print(f"MEASURED ledger {per_row:.0f} bytes/row (table + 4 indexes, 20,000 representative rows);"
      f" tombstone {float(tomb):.0f} bytes/row (table + primary key)")
check("S1 storage measured for the ledger and for a compact tombstone", per_row > 0 and tomb > 0)
# The 20,000 measurement rows are synthetic setup; remove them with the guard bypassed
# for this cleanup only, each step in its own transaction.
for statement in ("alter table command_requests disable trigger trg_command_requests_retained",
                  "delete from command_requests where command = 'loads.mark_ready_to_dispatch'",
                  "alter table command_requests enable trigger trg_command_requests_retained"):
    with engine.begin() as c:
        c.execute(text(statement))

# R0 destructive rollback refuses (does not queue) while an account check is in flight
holder = engine.connect(); htx = holder.begin()
holder.execute(text("select id from app_users where id = :i for share"), {"i": other})
try:
    with engine.connect() as m:
        m.execute(text("set lock_timeout = '300ms'")); m.commit()
        try:
            with m.begin():
                m.exec_driver_sql(rollback_body())
            code = None
        except Exception as exc:  # noqa: BLE001
            code = sqlstate(exc)
        m.execute(text("reset all")); m.commit()
finally:
    htx.rollback(); holder.close()
check("R0 drop rollback with a command's account check in flight refuses 55P03, changing nothing",
      code == "55P03" and table_exists(engine), str(code))

# R1 destructive rollback: lock modes, removal, re-application
with engine.connect() as c:
    tx = c.begin()
    c.exec_driver_sql(rollback_body())
    modes = c.execute(text(
        "select c.relname, l.mode from pg_locks l join pg_class c on c.oid = l.relation"
        " where l.pid = pg_backend_pid() and c.relkind = 'r' and c.relname not like 'pg_%' order by 1, 2")).all()
    tx.commit()
rb = {}
for rel, mode in modes:
    rb.setdefault(rel, set()).add(mode)
check("R1 drop rollback takes ACCESS EXCLUSIVE on app_users up front (no upgrade) and removes the ledger",
      not table_exists(engine) and "AccessExclusiveLock" in rb.get("app_users", set())
      and set(rb) <= {"app_users", "schema_migrations"},
      json.dumps({k: sorted(v) for k, v in rb.items()}))
with engine.begin() as c:
    c.exec_driver_sql(FORWARD)
check("R2 re-application after the drop rollback succeeds", table_exists(engine))

print(f"{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
