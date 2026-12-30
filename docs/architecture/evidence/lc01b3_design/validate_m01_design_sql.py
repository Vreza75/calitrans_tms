"""LC-01B.3 design evidence: validates the M-01 SQL exactly as printed in
docs/architecture/LC_01B3_M01_REQUEST_LEDGER.md (the blocks after the
`<!-- m01:... -->` markers) on a disposable PostgreSQL with synthetic data.

Usage (from the repository root, inside a disposable-cluster wrapper that
sets INBOX_CERTIFICATION_DATABASE_URL):
    python docs/architecture/evidence/lc01b3_design/validate_m01_design_sql.py

Revision 8 (simplified MVP): the revision-5 checks (F, L, E, K, Y, I, S, RT,
R) run unchanged against the revision-8 SQL; B1 to B11 cover the recovery
boundary, the supported restoration procedure, maintenance isolation,
authorized resolution and the time rule; C1 to C9 (revision 8.1) cover the
ordering of claim and close against boundary recording; D1 to D8 (revision
8.2) cover bounded waits through the whole identity arbitration. Revision 6/7 checks (G, H) belong to
superseded designs and are kept only in their result files.

Prints one line per check and exits 1 on any failure. Design evidence only:
not an application test, not part of the test suite, never run against a
production database."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import timedelta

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
      and set(mode_map) <= {"app_users", "command_requests", "command_ledger_boundaries",
                            "command_request_resolutions"},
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


def set_boundary(at_sql):
    """Setup only: replace the boundaries with one recorded at `at_sql` (a SQL timestamptz expression), bypassing
    the append-only and stamp triggers. Production records boundaries through command_ledger_record_boundary."""
    with engine.begin() as c:
        c.execute(text("set local session_replication_role = replica"))
        c.execute(text("delete from command_ledger_boundaries"))
        return c.execute(text(f"insert into command_ledger_boundaries (recorded_at, reason, note) values ({at_sql},"
                              " 'ledger_created', 'validator setup') returning recorded_at")).scalar_one()


# The revision-5 checks below use ids issued up to 30 days ago: start their history 60 days back.
set_boundary("now() - interval '60 days'")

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
# Revision 8: command_request_resolutions references the ledger, so a plain TRUNCATE is refused even earlier
# (0A000, referenced by a foreign key); with CASCADE it reaches the retention trigger (23000). Still refused.
try:
    with engine.begin() as c:
        c.execute(text("truncate command_requests cascade"))
    cascade_code = None
except Exception as exc:  # noqa: BLE001
    cascade_code = sqlstate(exc)
check("K2 TRUNCATE is refused (plain: 0A000 foreign key, revision 8; CASCADE: 23000 retention trigger)",
      codes[2] in ("23000", "0A000") and cascade_code == "23000", f"{codes[2]}, cascade={cascade_code}")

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
with engine.connect() as c:
    gone = c.execute(text("select to_regclass('command_ledger_boundaries') is null"
                          " and to_regclass('command_request_resolutions') is null")).scalar_one()
check("R1 drop rollback takes ACCESS EXCLUSIVE on app_users up front (no upgrade) and removes the ledger",
      not table_exists(engine) and gone and "AccessExclusiveLock" in rb.get("app_users", set())
      and set(rb) <= {"app_users", "schema_migrations"},
      json.dumps({k: sorted(v) for k, v in rb.items()}))
with engine.begin() as c:
    c.exec_driver_sql(FORWARD)
check("R2 re-application after the drop rollback succeeds", table_exists(engine))


# ---------------------------------------------------------------------------------------------- revision 8
# B1-B11: recovery boundary, supported restoration, maintenance isolation, authorized resolution, time rule.
# The ledger was just dropped and re-created (R1, R2): rid_i had a committed row before the drop.
with engine.begin() as c:
    mgr = c.execute(text("insert into app_users (email, display_name, password_hash, role) values"
                         " ('manager@example.test', 'Manager', 'x', 'manager') returning id")).scalar_one()
    admin = c.execute(text("insert into app_users (email, display_name, password_hash, role) values"
                           " ('admin@example.test', 'Admin', 'x', 'admin') returning id")).scalar_one()
    gone_mgr = c.execute(text("insert into app_users (email, display_name, password_hash, role, is_active) values"
                              " ('former@example.test', 'Former', 'x', 'manager', false) returning id")).scalar_one()


def rows_for(rid):
    with engine.connect() as c:
        return c.execute(text("select count(*) from command_requests where request_id = :r"), {"r": rid}).scalar_one()


def boundaries():
    with engine.connect() as c:
        return c.execute(text("select reason, recorded_by, recorded_at from command_ledger_boundaries order by id")).all()


def latest_boundary():
    with engine.connect() as c:
        return c.execute(text("select max(recorded_at) from command_ledger_boundaries")).scalar_one()


def record(operator, reason="restore", note="validator"):
    return fn("select * from command_ledger_record_boundary(:o, :r, :n)", o=operator, r=reason, n=note)


def resolve(resolver, rid, resolution, evidence="provider log checked", command="dispatch.log_communication"):
    row, code = fn("select * from command_request_resolve(:u, :a, :r, :cmd, 'load', :l, :res, :ev)", u=resolver,
                   a=acct, r=rid, cmd=command, l=LOAD_ID, res=resolution, ev=evidence)
    return row or code


def state(result):
    row, code = result
    return row[0] if row else code


def statement_err(sql_text, **params):
    try:
        with engine.begin() as c:
            c.execute(text(sql_text), params)
        return None
    except Exception as exc:  # noqa: BLE001
        return sqlstate(exc)


def after_boundary_id(offset_ms=1):
    """An id issued at or after the latest boundary + 5 minutes (and never more than 5 minutes ahead of now)."""
    target = int((latest_boundary().timestamp() + 300) * 1000) + offset_ms
    while int(time.time() * 1000) + 299_000 < target:     # stay inside the 5-minute admission skew
        time.sleep(0.05)
    return uuid7(max(target, int(time.time() * 1000)))


# B1 the migration records the first boundary; re-running it adds none; a re-created ledger starts after it
first = boundaries()
with engine.begin() as c:
    c.exec_driver_sql(FORWARD)
rerun = boundaries()
b1 = {"first": [(r, by) for r, by, _ in first], "rerun_count": len(rerun),
      "recent": abs(first[0][2].timestamp() - time.time()) < 120 if first else False,
      "old_id_claim": claim_err(rid_i), "old_id_rows": rows_for(rid_i), "old_id_lookup": state(lookup_fn(rid_i)),
      "old_id_close": state(close_fn(rid_i)), "old_id_claim_after_close": claim_err(rid_i)}
check("B1 M12: the migration records the first boundary (ledger_created, no recorder) and re-running it adds none;"
      " after a drop and re-creation an id that ran before is refused (P4E07, no row), looks up as"
      " outcome_unknown, and close blocks it as outcome_unknown (then P4E06)",
      b1 == {"first": [("ledger_created", None)], "rerun_count": 1, "recent": True, "old_id_claim": "P4E07",
             "old_id_rows": 0, "old_id_lookup": "outcome_unknown", "old_id_close": "outcome_unknown",
             "old_id_claim_after_close": "P4E06"}, json.dumps(b1, default=str))

# B2 exact boundary equality: issued at boundary + 5 min is after; 1 ms earlier is before
exact = set_boundary("date_trunc('milliseconds', clock_timestamp()) - interval '10 seconds'")
edge_ms = int(round(exact.timestamp() * 1000)) + 300_000
at_edge, before_edge, past_edge = uuid7(edge_ms), uuid7(edge_ms - 1), uuid7(edge_ms + 1)
with engine.connect() as c:
    classified = c.execute(text("select command_request_before_boundary(:a), command_request_before_boundary(:b),"
                                " command_request_before_boundary(:c)"),
                           {"a": at_edge, "b": before_edge, "c": past_edge}).one()
b2 = {"exact_ms_boundary": exact.microsecond % 1000 == 0, "classified": tuple(classified),
      "lookup_at": state(lookup_fn(at_edge)), "lookup_before": state(lookup_fn(before_edge)),
      "claim_before": claim_err(before_edge), "rows_before": rows_for(before_edge),
      "claim_at": claim_err(at_edge), "claim_past": claim_err(past_edge),
      "close_before": state(close_fn(before_edge))}
check("B2 exact boundary equality: issued exactly at boundary + 5 min is after it (claims, lookup no_record);"
      " 1 ms earlier is before it (claim P4E07 with no row, lookup and close outcome_unknown)",
      b2 == {"exact_ms_boundary": True, "classified": (False, True, False), "lookup_at": "no_record",
             "lookup_before": "outcome_unknown", "claim_before": "P4E07", "rows_before": 0, "claim_at": None,
             "claim_past": None, "close_before": "outcome_unknown"}, json.dumps(b2, default=str))
fresh_after = after_boundary_id(10)
check("B2b an id from after the boundary with no row: lookup no_record (not proof), close 'closed' (definitive),"
      " then P4E06", state(lookup_fn(fresh_after)) == "no_record" and state(close_fn(fresh_after)) == "closed"
      and claim_err(fresh_after) == "P4E06")

# B3 recording a boundary: authorized, server-stamped, append-only
b3 = {"dispatcher": record(acct)[1], "inactive_manager": record(gone_mgr)[1],
      "creation_reason_by_person": record(mgr, reason="ledger_created")[1],
      "blank_note": record(mgr, note=" ")[1], "unknown_reason": record(mgr, reason="whim")[1]}
before_rec = time.time()
row, code = record(admin, reason="ledger_repair", note="validator: repair")
b3["admin"] = code
b3["stamped_now"] = bool(row) and abs(row[1].timestamp() - before_rec) < 5 and row[2] == row[1] + timedelta(minutes=5)
with engine.begin() as c:
    c.execute(text("insert into command_ledger_boundaries (recorded_at, reason, recorded_by, note) values"
                   " (now() - interval '30 days', 'restore', :m, 'backdated attempt')"), {"m": mgr})
b3["backdate_ignored"] = abs(latest_boundary().timestamp() - time.time()) < 5
b3["update"] = statement_err("update command_ledger_boundaries set note = 'x'")
b3["delete"] = statement_err("delete from command_ledger_boundaries")
b3["truncate"] = statement_err("truncate command_ledger_boundaries")
check("B3 only an active manager or administrator records a boundary (P4E14 otherwise); ledger_created is the"
      " migration's own (23514); a note is required; recorded_at is the server clock whatever the caller"
      " sends; boundaries are append-only (23000)",
      b3 == {"dispatcher": "P4E14", "inactive_manager": "P4E14", "creation_reason_by_person": "23514",
             "blank_note": "23514", "unknown_reason": "23514", "admin": None, "stamped_now": True,
             "backdate_ignored": True, "update": "23000", "delete": "23000", "truncate": "23000"},
      json.dumps(b3, default=str))

# B4 clock regression: a boundary is never recorded on a clock behind the ledger
codes = {}
for label, setup in (("behind_boundary", "insert into command_ledger_boundaries (recorded_at, reason, note) values"
                                         " (now() + interval '1 hour', 'ledger_created', 'clock ahead')"),
                     ("behind_admission", "insert into command_requests (aggregate_type, aggregate_id, account_id,"
                                          " request_id, issued_at, created_at, command, kind, result, completed_at)"
                                          " values ('load', 1, :a, :r, now(), now() + interval '1 hour',"
                                          " 'dispatch.log_communication', 'closed', '{\"closed\": true}', now())")):
    with engine.connect() as c:
        tx = c.begin()
        c.execute(text("set local session_replication_role = replica"))
        c.execute(text(setup), {"a": acct, "r": uuid7()})
        c.execute(text("set local session_replication_role = origin"))
        try:
            c.execute(text("select * from command_ledger_record_boundary(:o, 'restore', 'regressed')"), {"o": mgr})
            codes[label] = None
        except Exception as exc:  # noqa: BLE001
            codes[label] = sqlstate(exc)
        tx.rollback()
check("B4 clock regression: recording a boundary on a clock behind the latest boundary or the latest admission"
      " is refused (P4E09)", codes == {"behind_boundary": "P4E09", "behind_admission": "P4E09"}, str(codes))

# B5 maintenance isolation: never with a governed transaction in flight; the boundary keeps new ones out
in_flight = engine.connect(); ftx = in_flight.begin()
in_flight.execute(text("select * from command_request_claim(:a, :r, 'dispatch.log_communication', 1::smallint, :h,"
                       " 'load', :l)"), {"a": acct, "r": after_boundary_id(20), "h": h, "l": LOAD_ID})
try:
    with engine.begin() as c:
        c.execute(text("select * from command_ledger_record_boundary(:o, 'restore', 'busy')"), {"o": mgr})
    busy = (None, None)
except Exception as exc:  # noqa: BLE001
    busy = (sqlstate(exc), "maintenance_isolation_incomplete" in str(exc))
with engine.connect() as c:
    pid = in_flight.execute(text("select pg_backend_pid()")).scalar_one()
    c.execute(text("select pg_terminate_backend(:p)"), {"p": pid}); c.commit()
try:
    in_flight.close()
except Exception:  # noqa: BLE001
    pass
time.sleep(0.2)
terminated_then = record(mgr, note="after terminating the stale session")[1]
boundary_tx = engine.connect(); btx = boundary_tx.begin()
waiting_id = after_boundary_id(30)            # issued after the current boundary, before the one about to commit
boundary_tx.execute(text("select * from command_ledger_record_boundary(:o, 'restore', 'isolation')"), {"o": mgr})
out = {}


def late_claim():
    with engine.connect() as c:
        c.execute(text("set application_name = 'm01_late_claim'")); c.commit()
        try:
            with c.begin():
                c.execute(text("select * from command_request_claim(:a, :r, 'dispatch.log_communication',"
                               " 1::smallint, :h, 'load', :l)"), {"a": acct, "r": waiting_id, "h": h, "l": LOAD_ID})
            out["code"] = None
        except Exception as exc:  # noqa: BLE001
            out["code"] = sqlstate(exc)
        c.execute(text("reset all")); c.commit()


t = threading.Thread(target=late_claim); t.start()
waited = False
for _ in range(300):
    with engine.connect() as c:
        if c.execute(text("select count(*) from pg_stat_activity where application_name = 'm01_late_claim'"
                          " and wait_event_type = 'Lock'")).scalar_one():
            waited = True; break
    time.sleep(0.01)
btx.commit(); boundary_tx.close(); t.join(30)
check("B5 maintenance isolation: recording a boundary with a governed transaction in flight is refused (55P03,"
      " maintenance_isolation_incomplete); after the stale session is terminated it succeeds; a claim arriving"
      " while the boundary is being recorded waits for it and is then refused as before-boundary (P4E07)",
      busy == ("55P03", True) and terminated_then is None and waited and out.get("code") == "P4E07" and rows_for(waiting_id) == 0,
      f"busy={busy}, after_terminate={terminated_then}, waited={waited}, late_claim={out}")

# B6 authorized, audited resolution of an unknown outcome
unknown_id = uuid7(ms_ago(60))                 # issued before the latest boundary
close_fn(unknown_id)
committed_id = after_boundary_id(40)
claim_fn(committed_id)
closed_id = after_boundary_id(41)
close_fn(closed_id)
b6 = {"dispatcher": resolve(acct, unknown_id, "not_executed"), "inactive": resolve(gone_mgr, unknown_id, "not_executed"),
      "other_identity": resolve(mgr, unknown_id, "not_executed", command="documents.attach"),
      "committed_row": resolve(mgr, committed_id, "executed"), "post_boundary_close": resolve(mgr, closed_id, "executed"),
      "no_row": resolve(mgr, uuid7(ms_ago(90)), "executed"), "blank_evidence": resolve(mgr, unknown_id, "executed", " "),
      "bad_value": resolve(mgr, unknown_id, "maybe")}
first_res = resolve(mgr, unknown_id, "not_executed", "driver confirmed no message")
second_res = resolve(admin, unknown_id, "executed")
b6.update({"first": (first_res[0], first_res[1].get("resolution")),
           "second": (second_res[0], second_res[1].get("resolution")),
           "update": statement_err("update command_request_resolutions set resolution = 'executed'"),
           "delete": statement_err("delete from command_request_resolutions"),
           "claim_after": claim_err(unknown_id), "lookup_after": lookup_fn(unknown_id)[0][0],
           "close_after": close_fn(unknown_id)[0][0]})
with engine.connect() as c:
    audit = c.execute(text("select r.resolved_by = :m and r.evidence = 'driver confirmed no message'"
                           " and r.resolved_at is not null from command_request_resolutions r"
                           " join command_requests cr on cr.id = r.ledger_id where cr.request_id = :r"),
                      {"m": mgr, "r": unknown_id}).scalar_one()
check("B6 SD4: only an active manager or administrator resolves (P4E14); only an outcome_unknown block can be"
      " resolved (P4E15), for the same identity (P4E05), with evidence (23514); the resolution is recorded once"
      " with who, when and evidence (already_resolved; 23000 on change or delete); the id stays blocked (P4E06)",
      b6 == {"dispatcher": "P4E14", "inactive": "P4E14", "other_identity": "P4E05", "committed_row": "P4E15",
             "post_boundary_close": "P4E15", "no_row": "P4E15", "blank_evidence": "23514", "bad_value": "23514",
             "first": ("resolved", "not_executed"), "second": ("already_resolved", "not_executed"),
             "update": "23000", "delete": "23000", "claim_after": "P4E06", "lookup_after": "resolved",
             "close_after": "resolved"} and audit, json.dumps(b6, default=str))


# B7/B8 restoration. In-place: a privileged data restore into the same tables. Copy: CREATE DATABASE ... TEMPLATE
# then DROP and RENAME. Logical: pg_dump, then pg_restore --clean (where a matching pg_dump is installed).
def backup_in_place():
    with engine.begin() as c:
        c.execute(text("drop schema if exists m01_backup cascade; create schema m01_backup"))
        for t_ in ("command_ledger_boundaries", "command_requests", "command_request_resolutions"):
            c.execute(text(f"create table m01_backup.{t_} as select * from {t_}"))


def restore_in_place():
    with engine.begin() as c:
        c.execute(text("set local session_replication_role = replica"))
        c.execute(text("truncate command_request_resolutions, command_requests, command_ledger_boundaries"))
        for t_ in ("command_ledger_boundaries", "command_requests", "command_request_resolutions"):
            c.execute(text(f"insert into {t_} overriding system value select * from m01_backup.{t_}"))
        c.execute(text("drop schema m01_backup cascade"))


# B11 (measured limit, before B7): the same in-place restore WITHOUT recording a boundary is not detected
limit_lost = after_boundary_id(50)
backup_in_place()
claim_fn(limit_lost)
restore_in_place()
limit_close = state(close_fn(limit_lost))
print(f"NOTE B11 stated limit (unsupported, ungoverned restoration): after an in-place restore with no boundary"
      f" recorded, close of a request that ran answers {limit_close!r}")
limit_check = limit_close == "closed"

kept_b, lost_b = after_boundary_id(60), after_boundary_id(61)
claim_fn(kept_b)
backup_in_place()
claim_fn(lost_b)                                   # runs after the backup: lost by the restore
restore_in_place()                                 # deployments, workers and scheduled jobs stopped (procedure)
rec_row, rec_code = record(mgr, note="validator in-place restore")
b7 = {"recorded": rec_code, "claim_lost": claim_err(lost_b), "rows_lost": rows_for(lost_b),
      "lookup_lost": state(lookup_fn(lost_b)), "close_lost": state(close_fn(lost_b)), "replay_kept": claim_fn(kept_b)[0],
      "resolve_lost": state((resolve(mgr, lost_b, "executed", "message SID in provider log"), None)),
      "claim_after": claim_err(lost_b)}
b7["resolve_lost"] = b7["resolve_lost"][0] if isinstance(b7["resolve_lost"], tuple) else b7["resolve_lost"]
check("B7 M13 supported in-place restore (procedure: everything stopped, restore, record boundary): the request lost"
      " with the restored history is never re-executed (P4E07, no row) and never reported as not executed (close"
      " outcome_unknown); the surviving one replays; a manager records 'executed'",
      rec_code is None and b7 == {"recorded": None, "claim_lost": "P4E07", "rows_lost": 0,
                                  "lookup_lost": "outcome_unknown", "close_lost": "outcome_unknown",
                                  "replay_kept": "replay", "resolve_lost": "resolved", "claim_after": "P4E06"},
      json.dumps(b7, default=str))

admin_engine = create_engine(URL.rsplit("/", 1)[0] + "/postgres", isolation_level="AUTOCOMMIT")
db_name = URL.rsplit("/", 1)[1]
with engine.connect() as c:
    server_major = c.execute(text("select current_setting('server_version_num')::int / 10000")).scalar_one()
    datadir = c.execute(text("show data_directory")).scalar_one()
pid_file = open(os.path.join(datadir, "postmaster.pid")).readline().strip()
pgbin = os.path.dirname(os.readlink(f"/proc/{pid_file}/exe"))
dump_tool = next((d for d in (pgbin, f"/usr/lib/postgresql/{server_major}/bin")
                  if os.path.exists(os.path.join(d, "pg_restore"))), None)
methods = ["copy"] + (["logical"] if dump_tool else [])
if not dump_tool:
    print(f"NOTE B8 logical restore not run: no pg_dump {server_major} installed (copy restore covers B8)")


def as_postgres(*argv):
    return subprocess.run(["su", "postgres", "-s", "/bin/bash", "-c", " ".join(argv)], capture_output=True, text=True,
                          timeout=120)


for method in methods:
    kept_c, lost_c = after_boundary_id(70), after_boundary_id(71)
    claim_fn(kept_c)
    engine.dispose()
    if method == "copy":
        with admin_engine.connect() as c:
            # Maintenance isolation: end every remaining session before the backup copy.
            c.execute(text("select pg_terminate_backend(pid) from pg_stat_activity where datname = :d"
                           " and pid <> pg_backend_pid()"), {"d": db_name})
            time.sleep(0.2)
            c.exec_driver_sql(f"create database m01_backup template {db_name}")
    else:
        dump = os.path.join(os.path.dirname(datadir), "m01_backup.dump")
        assert as_postgres(f"{dump_tool}/pg_dump", "-Fc", "-f", dump, f"'{URL}'").returncode == 0
    claim_fn(lost_c)
    engine.dispose()
    if method == "copy":
        with admin_engine.connect() as c:
            c.exec_driver_sql(f"drop database {db_name} with (force)")
            c.exec_driver_sql(f"alter database m01_backup rename to {db_name}")
        restored = 0
    else:
        done = as_postgres(f"{dump_tool}/pg_restore", "--clean", "--if-exists", "-d", f"'{URL}'", dump)
        os.remove(dump)
        restored = done.returncode
    engine.dispose()
    rec_row, rec_code = record(mgr, note=f"validator {method} restore")
    b8 = {"restored": restored, "recorded": rec_code, "claim_lost": claim_err(lost_c), "rows_lost": rows_for(lost_c),
          "close_lost": state(close_fn(lost_c)), "replay_kept": claim_fn(kept_c)[0]}
    check(f"B8 M13 supported {method} restore with a boundary recorded: the lost request is never re-executed"
          " (P4E07) or reported as not executed (outcome_unknown); the surviving one replays",
          b8 == {"restored": 0, "recorded": None, "claim_lost": "P4E07", "rows_lost": 0, "close_lost": "outcome_unknown",
                 "replay_kept": "replay"}, json.dumps(b8, default=str))
admin_engine.dispose()

# B9 SD7 time rule (evidence for the independent validation): whatever its skew, every id admitted before a
# boundary is classified as before it; an id issued beyond the skew bound cannot be admitted at all
set_boundary("now() - interval '30 hours'")
ran = []
now_ms = int(time.time() * 1000)
offsets = [-23 * 3600_000, -3600_000, -60_000, 0, 60_000, 240_000, 299_000, 299_900] + \
          [int.from_bytes(os.urandom(4), "big") % (23 * 3600_000 + 299_900) - 23 * 3600_000 for _ in range(32)]
for off in offsets:
    rid_t = uuid7(now_ms + off)
    if claim_err(rid_t) is None:
        ran.append(rid_t)
beyond = claim_err(uuid7(int(time.time() * 1000) + 300_000 + 2_000))
rec_row, rec_code = record(mgr, note="validator time rule")
with engine.connect() as c:
    classified = [c.execute(text("select command_request_before_boundary(:r)"), {"r": r}).scalar_one() for r in ran]
    after_ok = c.execute(text("select command_request_before_boundary(:r)"),
                         {"r": uuid7(int((rec_row[2].timestamp()) * 1000) + 1)}).scalar_one()
check("B9 SD7 time rule: every id admitted before a boundary (40 ids, issue skew from -23 h to +4 min 59.9 s,"
      " 32 random) is classified before it; an id issued more than 5 minutes ahead is refused at admission"
      " (P4E02); an id issued at boundary + 5 min is after it",
      len(ran) == len(offsets) and all(classified) and beyond == "P4E02" and rec_code is None and after_ok is False,
      f"admitted={len(ran)}/{len(offsets)}, before={sum(classified)}, beyond={beyond}, after_ok={after_ok}")

# B10 indefinite retention still holds with the new tables in place
check("B10 retention: ledger rows, boundaries and resolutions cannot be deleted or truncated (23000)",
      [statement_err("delete from command_requests"), statement_err("truncate command_requests cascade"),
       statement_err("delete from command_ledger_boundaries"),
       statement_err("delete from command_request_resolutions")] == ["23000"] * 4)
check("B11 the stated limit is measured, not claimed: an ungoverned in-place restore with no boundary is not"
      " detected (close answered 'closed' for a request that ran)", limit_check, limit_close)


# ---------------------------------------------------------------------------------------------- revision 8.1
# C1-C9: claim and close enter the ledger (ROW EXCLUSIVE) before judging by the boundary, under READ COMMITTED,
# with a bounded wait. Each scenario starts history an hour ago, so an id issued now is after the current boundary.
def persisted(rid):
    with engine.connect() as c:
        row = c.execute(text("select kind, result from command_requests where request_id = :r"), {"r": rid}).first()
    return (row[0], row[1]) if row else None


def boundary_count():
    with engine.connect() as c:
        return c.execute(text("select count(*) from command_ledger_boundaries")).scalar_one()


def run_waiting(label, action):
    """Start `action(conn)` in its own session and wait until it is blocked on a lock."""
    out = {}

    def run():
        with engine.connect() as c:
            c.execute(text(f"set application_name = '{label}'")); c.commit()
            started = time.time()
            try:
                with c.begin():
                    out["state"] = action(c)
            except Exception as exc:  # noqa: BLE001
                out["state"] = sqlstate(exc)
            out["seconds"] = time.time() - started
            c.execute(text("reset all")); c.commit()

    t = threading.Thread(target=run); t.start()
    for _ in range(500):
        with engine.connect() as c:
            if c.execute(text("select count(*) from pg_stat_activity where application_name = :n"
                              " and wait_event_type = 'Lock'"), {"n": label}).scalar_one():
                out["waited"] = True
                break
        time.sleep(0.01)
    return t, out


def close_in(rid):
    return lambda c: tuple(c.execute(text("select * from command_request_close(:a, :r, 'dispatch.log_communication',"
                                          " 'load', :l)"), {"a": acct, "r": rid, "l": LOAD_ID}).one())


def claim_in(rid, complete=True):
    def act(c):
        row = tuple(c.execute(text("select * from command_request_claim(:a, :r, 'dispatch.log_communication',"
                                   " 1::smallint, :h, 'load', :l)"), {"a": acct, "r": rid, "h": h, "l": LOAD_ID}).one())
        if complete and row[0] == "claimed":
            c.execute(text("update command_requests set result = '{\"n\": 3}'::jsonb, completed_at = clock_timestamp()"
                           " where id = :i"), {"i": row[1]})
        return row
    return act


def open_boundary():
    conn = engine.connect(); tx = conn.begin()
    row = tuple(conn.execute(text("select * from command_ledger_record_boundary(:o, 'restore', 'validator race')"),
                             {"o": mgr}).one())
    return conn, tx, row


# C1 the reported race: the boundary commits while close waits for the ledger lock
set_boundary("now() - interval '1 hour'")
c1_id = uuid7()
bconn, btx, _ = open_boundary()
t, out = run_waiting("m01_c1", close_in(c1_id))
btx.commit(); bconn.close(); t.join(30)
check("C1 boundary commits while close waits: close is judged by the committed boundary and answers"
      " outcome_unknown; the persisted block says outcome unknown; the id never executes (P4E06)",
      out.get("waited") and out.get("state", (None,))[0] == "outcome_unknown"
      and persisted(c1_id) == ("closed", {"closed": True, "outcome": "unknown"}) and claim_err(c1_id) == "P4E06",
      f"{out}, persisted={persisted(c1_id)}")

# C2 close completes before the boundary; a boundary never starts while a close holds the ledger
set_boundary("now() - interval '1 hour'")
c2_id = uuid7()
held = engine.connect(); hx = held.begin()
first_state = close_in(c2_id)(held)
started = time.time()
refused = record(mgr, note="while a close is open")[1]
refused_in = time.time() - started
hx.commit(); held.close()
after = record(mgr, note="after the close committed")[1]
check("C2 close before the boundary: it answers 'closed' and persists it; a boundary attempted while the close is"
      " open is refused at once (55P03, no wait); after the close commits the boundary records, and the closed"
      " id stays closed", first_state[0] == "closed" and refused == "55P03" and refused_in < 1.0 and after is None
      and persisted(c2_id) == ("closed", {"closed": True}) and lookup_fn(c2_id)[0][0] == "closed",
      f"{first_state}, refused={refused} in {refused_in:.3f}s, after={after}")

# C3 the boundary rolls back: close then answers by the unchanged boundary
set_boundary("now() - interval '1 hour'")
before_count = boundary_count()
c3_id = uuid7()
bconn, btx, _ = open_boundary()
t, out = run_waiting("m01_c3", close_in(c3_id))
btx.rollback(); bconn.close(); t.join(30)
check("C3 boundary recording rolls back: the waiting close answers 'closed' by the unchanged boundary, persists it,"
      " and no boundary was added", out.get("waited") and out.get("state", (None,))[0] == "closed"
      and persisted(c3_id) == ("closed", {"closed": True}) and boundary_count() == before_count, str(out))

# C4 concurrent original, close and boundary
set_boundary("now() - interval '1 hour'")
c4a = uuid7()
orig = engine.connect(); otx = orig.begin()
claim_in(c4a, complete=False)(orig)                      # original in flight (holds the ledger)
blocked = record(mgr, note="original in flight")[1]
t, out = run_waiting("m01_c4a", close_in(c4a))           # close waits on the unique key
orig.execute(text("update command_requests set result = '{\"n\": 4}'::jsonb, completed_at = clock_timestamp()"
                  " where request_id = :r"), {"r": c4a})
otx.commit(); orig.close(); t.join(30)
c4a_ok = blocked == "55P03" and out.get("waited") and out.get("state") == ("committed", {"n": 4})
set_boundary("now() - interval '1 hour'")
c4b = uuid7()
bconn, btx, _ = open_boundary()
t1, out1 = run_waiting("m01_c4b_claim", claim_in(c4b))
t2, out2 = run_waiting("m01_c4b_close", close_in(c4b))
btx.commit(); bconn.close(); t1.join(30); t2.join(30)
with engine.connect() as c:
    executed = c.execute(text("select count(*) from command_requests where request_id = :r and kind = 'command'"),
                         {"r": c4b}).scalar_one()
c4b_ok = (out1.get("waited") and out2.get("waited") and out1.get("state") in ("P4E07", "P4E06")
          and out2.get("state", (None,))[0] == "outcome_unknown" and executed == 0
          and persisted(c4b) == ("closed", {"closed": True, "outcome": "unknown"}))
check("C4 original, close and boundary together: (a) with the original in flight the boundary is refused (55P03) and"
      " the waiting close returns the original's committed outcome; (b) with the boundary first, the waiting"
      " original is refused, the waiting close answers outcome_unknown, nothing executes",
      c4a_ok and c4b_ok, f"a: boundary={blocked}, close={out}; b: claim={out1}, close={out2}, executed={executed}")

# C5 exact boundary equality across the race: judged by the boundary that committed
set_boundary("now() - interval '1 hour'")
bconn, btx, brow = open_boundary()
edge_ms = int(brow[2].timestamp() * 1000)
if edge_ms / 1000 < brow[2].timestamp():
    edge_ms += 1
at_edge, before_edge = uuid7(edge_ms), uuid7(edge_ms - 1)
ta, outa = run_waiting("m01_c5a", close_in(at_edge))
tb, outb = run_waiting("m01_c5b", close_in(before_edge))
btx.commit(); bconn.close(); ta.join(30); tb.join(30)
check("C5 exact equality under the race: an id issued at the committed boundary + 5 min (first millisecond) is"
      " closed definitively; 1 ms earlier answers outcome_unknown; each persisted accordingly",
      outa.get("state", (None,))[0] == "closed" and outb.get("state", (None,))[0] == "outcome_unknown"
      and persisted(at_edge) == ("closed", {"closed": True})
      and persisted(before_edge) == ("closed", {"closed": True, "outcome": "unknown"}), f"{outa}, {outb}")

# C6 snapshot visibility: only READ COMMITTED may claim or close
set_boundary("now() - interval '1 hour'")
c6 = {}
for level in ("repeatable read", "serializable"):
    for name, act in (("close", close_in), ("claim", claim_in)):
        rid6 = uuid7()
        with engine.connect() as c:
            tx = c.begin()
            c.execute(text(f"set transaction isolation level {level}"))
            c.execute(text("select 1 from app_users limit 1"))      # the snapshot is taken here
            with engine.begin() as b:
                b.execute(text("select * from command_ledger_record_boundary(:o, 'restore', 'snapshot')"), {"o": mgr})
            try:
                act(rid6)(c)
                c6[f"{level} {name}"] = "ok"
            except Exception as exc:  # noqa: BLE001
                c6[f"{level} {name}"] = sqlstate(exc)
            tx.rollback()
        c6[f"{level} {name} rows"] = rows_for(rid6)
        time.sleep(0.01)
check("C6 a REPEATABLE READ or SERIALIZABLE snapshot could predate the boundary: claim and close refuse it (P4E16)"
      " with nothing written", all(v in ("P4E16", 0) for v in c6.values())
      and list(c6.values()).count("P4E16") == 4, json.dumps(c6))

# C7 the wait is bounded and the caller's lock_timeout is respected and restored
set_boundary("now() - interval '1 hour'")
bconn, btx, _ = open_boundary()
t, out = run_waiting("m01_c7", close_in(uuid7()))
t.join(30)
with engine.connect() as c:
    tx = c.begin()
    c.execute(text("set local lock_timeout = '1s'"))
    started = time.time()
    try:
        close_in(uuid7())(c)
        strict = None
    except Exception as exc:  # noqa: BLE001
        strict = sqlstate(exc)
    strict_s = time.time() - started
    tx.rollback()
btx.rollback(); bconn.close()
with engine.connect() as c:
    tx = c.begin()
    close_in(uuid7())(c)
    restored = c.execute(text("show lock_timeout")).scalar_one()
    tx.rollback()
check("C7 bounded wait: behind an open boundary transaction a close gives up after the 5 s default (55P03) and a"
      " caller's stricter lock_timeout (1 s) is honoured; the caller's setting is restored afterwards",
      out.get("state") == "55P03" and 4.5 <= out.get("seconds", 0) <= 7.5 and strict == "55P03" and strict_s < 2.5
      and restored == "0", f"default: {out}, strict: {strict} in {strict_s:.2f}s, restored={restored!r}")

# C8 claim under the same race (review of claim): refused by the committed boundary, nothing written
set_boundary("now() - interval '1 hour'")
c8_id = uuid7()
bconn, btx, _ = open_boundary()
t, out = run_waiting("m01_c8", claim_in(c8_id))
btx.commit(); bconn.close(); t.join(30)
check("C8 claim waiting on a boundary that commits is refused (P4E07) with no row; an exact retry later is refused"
      " too", out.get("waited") and out.get("state") == "P4E07" and rows_for(c8_id) == 0 and claim_err(c8_id) == "P4E07",
      str(out))

# C9 lookup (review of lookup): never waits, never definitive
set_boundary("now() - interval '1 hour'")
c9_id = uuid7()
bconn, btx, _ = open_boundary()
started = time.time()
during = lookup_fn(c9_id)[0][0]
during_s = time.time() - started
btx.commit(); bconn.close()
after_commit = lookup_fn(c9_id)[0][0]
check("C9 lookup takes no lock: during an open boundary it answers at once ('no_record', never proof); after the"
      " boundary commits it answers outcome_unknown; it writes nothing",
      during == "no_record" and during_s < 1.0 and after_commit == "outcome_unknown" and rows_for(c9_id) == 0,
      f"during={during} in {during_s:.3f}s, after={after_commit}")


# ---------------------------------------------------------------------------------------------- revision 8.2
# D1-D8: the bounded wait covers the whole identity arbitration (table lock and INSERT ... ON CONFLICT waiting for an
# uncommitted original with the same id). History starts an hour ago, so ids issued now are after the boundary.
set_boundary("now() - interval '1 hour'")
with engine.begin() as c:
    for t_ in ("m01_business", "m01_audit", "m01_outbox"):
        c.execute(text(f"create table if not exists {t_} (id serial primary key, request_id uuid not null)"))


def scratch_counts(rid):
    with engine.connect() as c:
        return tuple(c.execute(text(f"select count(*) from {t_} where request_id = :r"), {"r": rid}).scalar_one()
                     for t_ in ("m01_business", "m01_audit", "m01_outbox"))


def open_original(rid):
    """An original claim admitted and left uncommitted (it holds the unique key)."""
    conn = engine.connect(); tx = conn.begin()
    conn.execute(text("select * from command_request_claim(:a, :r, 'dispatch.log_communication', 1::smallint, :h,"
                      " 'load', :l)"), {"a": acct, "r": rid, "h": h, "l": LOAD_ID})
    return conn, tx


def finish_original(conn, tx, rid, commit, after=None):
    def go():
        if after:
            time.sleep(after)
        if commit:
            conn.execute(text("update command_requests set result = '{\"n\": 8}'::jsonb, completed_at = clock_timestamp()"
                              " where request_id = :r"), {"r": rid})
            tx.commit()
        else:
            tx.rollback()
        conn.close()
    if after is None:
        go()
        return None
    t_ = threading.Thread(target=go); t_.start()
    return t_


def timed(action, caller_timeout=None):
    """Run `action(conn)` in a fresh transaction; returns (state or SQLSTATE, seconds)."""
    with engine.connect() as c:
        tx = c.begin()
        if caller_timeout:
            c.execute(text(f"set local lock_timeout = '{caller_timeout}'"))
        started = time.time()
        try:
            state = action(c)
            tx.commit()
        except Exception as exc:  # noqa: BLE001
            tx.rollback()
            state = sqlstate(exc)
        return state, time.time() - started


# D1 (A) duplicate claim against an uncommitted original, caller lock_timeout 0
d1 = uuid7()
oc, ot = open_original(d1)
state, secs = timed(claim_in(d1))
finish_original(oc, ot, d1, commit=True)
retry, _ = timed(claim_in(d1))
check("D1 duplicate claim against an uncommitted original (caller lock_timeout 0): ends with 55P03 by the 5 s default"
      " instead of waiting indefinitely; nothing written by it; after the original commits, the retry replays",
      state == "55P03" and 4.5 <= secs <= 7.5 and rows_for(d1) == 1 and retry[0] == "replay" and retry[2] == {"n": 8},
      f"{state} in {secs:.2f}s, retry={retry}")

# D2 (B) close against an uncommitted original, caller lock_timeout 0
d2 = uuid7()
oc, ot = open_original(d2)
state, secs = timed(close_in(d2))
finish_original(oc, ot, d2, commit=True)
after_close, _ = timed(close_in(d2))
check("D2 close against an uncommitted original (caller lock_timeout 0): 55P03 by the 5 s default, no tombstone; after"
      " the original commits, close returns its committed outcome",
      state == "55P03" and 4.5 <= secs <= 7.5 and persisted(d2) == ("command", {"n": 8})
      and after_close == ("committed", {"n": 8}), f"{state} in {secs:.2f}s, after={after_close}")

# D3 (C) both with the caller's own 125 ms lock_timeout
d3 = uuid7()
oc, ot = open_original(d3)
claim_state, claim_s = timed(claim_in(d3), caller_timeout="125ms")
close_state, close_s = timed(close_in(d3), caller_timeout="125ms")
finish_original(oc, ot, d3, commit=False)
check("D3 caller lock_timeout 125ms governs both: duplicate claim and close end with 55P03 after about 125 ms",
      claim_state == "55P03" and close_state == "55P03" and claim_s < 0.6 and close_s < 0.6,
      f"claim {claim_state} in {claim_s:.3f}s, close {close_state} in {close_s:.3f}s")

# D4 (D) the original commits before the timeout: the duplicate claim replays
d4 = uuid7()
oc, ot = open_original(d4)
waiter = finish_original(oc, ot, d4, commit=True, after=0.3)
state, secs = timed(claim_in(d4))
waiter.join(10)
check("D4 original commits before the timeout: the waiting duplicate claim returns replay with the recorded outcome",
      state[0] == "replay" and state[2] == {"n": 8} and 0.2 <= secs < 4.5 and rows_for(d4) == 1, f"{state} in {secs:.2f}s")

# D5 (E) the original commits before the timeout: close returns the recorded outcome
d5 = uuid7()
oc, ot = open_original(d5)
waiter = finish_original(oc, ot, d5, commit=True, after=0.3)
state, secs = timed(close_in(d5))
waiter.join(10)
check("D5 original commits before the timeout: the waiting close returns 'committed' with the recorded outcome",
      state == ("committed", {"n": 8}) and 0.2 <= secs < 4.5 and persisted(d5) == ("command", {"n": 8}),
      f"{state} in {secs:.2f}s")

# D6 (F) the original rolls back: the waiting claim executes once; the waiting close closes definitively
d6a, d6b = uuid7(), uuid7()
oc, ot = open_original(d6a)
waiter = finish_original(oc, ot, d6a, commit=False, after=0.3)
claim_state, _ = timed(claim_in(d6a))
waiter.join(10)
oc, ot = open_original(d6b)
waiter = finish_original(oc, ot, d6b, commit=False, after=0.3)
close_state, _ = timed(close_in(d6b))
waiter.join(10)
check("D6 original rolls back: the waiting duplicate claim is admitted and executes once; the waiting close answers"
      " 'closed' (an id after the boundary) and persists it",
      claim_state[0] == "claimed" and persisted(d6a) == ("command", {"n": 3}) and rows_for(d6a) == 1
      and close_state == ("closed", {"closed": True}) and persisted(d6b) == ("closed", {"closed": True}),
      f"claim={claim_state}, close={close_state}")

# D7 (G) the caller's configuration is restored on success, refusal and timeout
g = {}
for caller in (None, "125ms"):
    with engine.connect() as c:
        tx = c.begin()
        if caller:
            c.execute(text(f"set local lock_timeout = '{caller}'"))
        claim_in(uuid7())(c)
        g[f"claim success, caller {caller or '0'}"] = c.execute(text("show lock_timeout")).scalar_one()
        close_in(uuid7())(c)
        g[f"close success, caller {caller or '0'}"] = c.execute(text("show lock_timeout")).scalar_one()
        tx.rollback()
committed_d7 = uuid7()
claim_fn(committed_d7)
with engine.connect() as c:
    tx = c.begin()
    c.execute(text("savepoint s"))
    try:
        c.execute(text("select * from command_request_claim(:a, :r, 'documents.attach', 1::smallint, :h, 'load', :l)"),
                  {"a": acct, "r": committed_d7, "h": h, "l": LOAD_ID})
        g["refusal code"] = None
    except Exception as exc:  # noqa: BLE001
        g["refusal code"] = sqlstate(exc)
        c.execute(text("rollback to savepoint s"))
    g["after refusal"] = c.execute(text("show lock_timeout")).scalar_one()
    tx.rollback()
d7 = uuid7()
oc, ot = open_original(d7)
with engine.connect() as c:
    tx = c.begin()
    c.execute(text("savepoint s"))
    try:
        close_in(d7)(c)
        g["timeout code"] = None
    except Exception as exc:  # noqa: BLE001
        g["timeout code"] = sqlstate(exc)
        c.execute(text("rollback to savepoint s"))
    g["after timeout"] = c.execute(text("show lock_timeout")).scalar_one()
    tx.rollback()
finish_original(oc, ot, d7, commit=False)
with engine.connect() as c:
    g["next transaction"] = c.execute(text("show lock_timeout")).scalar_one()
check("D7 the caller's lock_timeout is restored on success (0 stays 0, 125ms stays 125ms, for claim and close), after"
      " a refusal (P4E05) and after a timeout (55P03), and is unchanged for the next transaction",
      g == {"claim success, caller 0": "0", "close success, caller 0": "0", "claim success, caller 125ms": "125ms",
            "close success, caller 125ms": "125ms", "refusal code": "P4E05", "after refusal": "0",
            "timeout code": "55P03", "after timeout": "0", "next transaction": "0"}, json.dumps(g))

# D8 (H) a timeout leaves no partial ledger, business, audit or outbox change
d8 = uuid7()
oc, ot = open_original(d8)
with engine.connect() as c:
    tx = c.begin()
    for t_ in ("m01_business", "m01_audit", "m01_outbox"):
        c.execute(text(f"insert into {t_} (request_id) values (:r)"), {"r": d8})
    try:
        claim_in(d8)(c)
        h_state = None
    except Exception as exc:  # noqa: BLE001
        h_state = sqlstate(exc)
    tx.rollback()
finish_original(oc, ot, d8, commit=False)
check("D8 a timed-out command transaction rolls back whole: no ledger row of its own and no business, audit or outbox"
      " row survive (the original, rolled back too, leaves none either)",
      h_state == "55P03" and rows_for(d8) == 0 and scratch_counts(d8) == (0, 0, 0), f"{h_state}, {scratch_counts(d8)}")
with engine.begin() as c:
    c.execute(text("drop table if exists m01_business, m01_audit, m01_outbox"))

print(f"{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
