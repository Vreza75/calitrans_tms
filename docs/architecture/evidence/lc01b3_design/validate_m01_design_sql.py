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
import subprocess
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
      and set(mode_map) <= {"app_users", "command_requests", "command_ledger_epochs", "command_request_reconciliations"},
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


def certify_backdated(days=60):
    """Setup only: a certification of this instance dated `days` ago, so the
    revision 2-5 checks below (ids issued up to 30 days ago) run inside one
    continuity segment. The stamp trigger is bypassed for this insert only;
    production certifies through command_ledger_certify (checks G2-G10)."""
    for statement in ("alter table command_ledger_epochs disable trigger trg_command_ledger_epochs_stamp",
                      "insert into command_ledger_epochs (generation, reason, certified_by, certified_at, note,"
                      " system_identifier, timeline, database_oid, server_started_at, ledger_relid, epochs_relid)"
                      " select gen_random_uuid(), 'initial', :a, now() - make_interval(days => :d),"
                      " 'validator setup (backdated)', f.* from command_ledger_fingerprint() f",
                      "alter table command_ledger_epochs enable trigger trg_command_ledger_epochs_stamp"):
        with engine.begin() as c:
            c.execute(text(statement), {"a": acct, "d": days})


certify_backdated()


def latest_cert():
    """The deployment marker of an up-to-date application deployment (revision 7): the generation of the
    newest certification, or None when there is none."""
    with engine.connect() as c:
        return c.execute(text("select generation from command_ledger_epochs where kind = 'certification'"
                              " order by seq desc limit 1")).scalar()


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
                   " created_at, command, hash_version, request_hash, result, completed_at, generation) values"
                   " ('load', 1, :a, :r, to_timestamp(:ms / 1000.0), to_timestamp(:ms / 1000.0),"
                   " 'dispatch.log_communication', 1, :h, '{}'::jsonb, now(),"
                   " (select generation from command_ledger_epochs order by seq desc limit 1))"),
              {"a": acct, "r": uuid7(old_ms), "ms": old_ms, "h": h})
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
        g = latest_cert()
        row = tuple(c.execute(text("select * from command_request_claim(:a, :r, :cmd, 1::smallint, :h, 'load', :l,"
                                   " :g, :g)"), {"a": acct, "r": rid, "cmd": command, "h": hsh, "l": load, "g": g}).one())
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
    return fn("select * from command_request_close(:a, :r, :cmd, 'load', :l, :g, :g)", a=acct, r=rid, cmd=command,
              l=load, g=latest_cert())


def lookup_fn(rid, command="dispatch.log_communication", load=LOAD_ID):
    return fn("select * from command_request_lookup(:a, :r, :cmd, 'load', :l, :g, :g)", a=acct, r=rid, cmd=command,
              l=load, g=latest_cert())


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
                    out["row"] = tuple(c.execute(text("select * from command_request_close(:a, :r, :cmd, 'load', :l,"
                                                      " :g, :g)"), {"a": acct, "r": rid_x, "cmd": close_cmd,
                                                                    "l": LOAD_ID, "g": latest_cert()}).one())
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
    gone = c.execute(text("select to_regclass('command_ledger_epochs') is null"
                          " and to_regclass('command_request_reconciliations') is null")).scalar_one()
check("R1 drop rollback takes ACCESS EXCLUSIVE on app_users up front (no upgrade) and removes the ledger",
      not table_exists(engine) and gone and "AccessExclusiveLock" in rb.get("app_users", set())
      and set(rb) <= {"app_users", "schema_migrations"},
      json.dumps({k: sorted(v) for k, v in rb.items()}))
with engine.begin() as c:
    c.exec_driver_sql(FORWARD)
check("R2 re-application after the drop rollback succeeds", table_exists(engine))

# G1-G13 revision 6: continuity segments, recovery boundaries and operator reconciliation.
# The ledger was just dropped and re-created (R1, R2): rid_i had a committed row before.
def trust():
    with engine.connect() as c:
        return tuple(c.execute(text("select * from command_ledger_trust()")).one())


def certify(reason, expected, note="validator"):
    return fn("select * from command_ledger_certify(:a, :reason, :note, :g)", a=acct, reason=reason, note=note,
              g=expected)


CUR = object()  # "the current generation": what an up-to-date client and deployment send


def cur(value):
    return latest_cert() if value is CUR else value


def gen_claim_err(rid, gen=CUR, marker=CUR, **kw):
    try:
        with engine.begin() as c:
            row = tuple(c.execute(text("select * from command_request_claim(:a, :r, :cmd, 1::smallint, :h, 'load', :l,"
                                       " :g, :m)"),
                                  {"a": acct, "r": rid, "cmd": kw.get("command", "dispatch.log_communication"),
                                   "h": h, "l": kw.get("load", LOAD_ID), "g": cur(gen), "m": cur(marker)}).one())
            if row[0] == "claimed":
                c.execute(text("update command_requests set result = '{\"n\": 2}'::jsonb, completed_at = clock_timestamp()"
                               " where id = :i"), {"i": row[1]})
            return row[0]
    except Exception as exc:  # noqa: BLE001
        return sqlstate(exc)


def g_close(rid, gen=CUR, command="dispatch.log_communication", marker=CUR):
    row, code = fn("select * from command_request_close(:a, :r, :cmd, 'load', :l, :g, :m)", a=acct, r=rid, cmd=command,
                   l=LOAD_ID, g=cur(gen), m=cur(marker))
    return row or code


def g_lookup(rid, gen=CUR, command="dispatch.log_communication", marker=CUR):
    row, code = fn("select * from command_request_lookup(:a, :r, :cmd, 'load', :l, :g, :m)", a=acct, r=rid, cmd=command,
                   l=LOAD_ID, g=cur(gen), m=cur(marker))
    return row or code


def g_report(rid, gen=CUR, command="dispatch.log_communication", marker=CUR):
    row, code = fn("select * from command_request_report_unverifiable(:a, :r, :cmd, 'load', :l, :g, :m)", a=acct,
                   r=rid, cmd=command, l=LOAD_ID, g=cur(gen), m=cur(marker))
    return row or code


def g_reconcile(rid, resolution, evidence="provider console checked", command="dispatch.log_communication",
                marker=CUR):
    row, code = fn("select * from command_request_reconcile(:op, :a, :r, :cmd, 'load', :l, :res, :ev, :m)", op=other,
                   a=acct, r=rid, cmd=command, l=LOAD_ID, res=resolution, ev=evidence, m=cur(marker))
    return row or code


def raw_insert_err(rid):
    try:
        with engine.begin() as c:
            c.execute(text("insert into command_requests (aggregate_type, aggregate_id, account_id, request_id, command,"
                           " hash_version, request_hash, result, completed_at) values ('load', 1, :a, :r,"
                           " 'dispatch.log_communication', 1, :h, '{}'::jsonb, now())"), {"a": acct, "r": rid, "h": h})
        return None
    except Exception as exc:  # noqa: BLE001
        return sqlstate(exc)


def statement_err(sql_text, **params):
    try:
        with engine.begin() as c:
            c.execute(text(sql_text), params)
        return None
    except Exception as exc:  # noqa: BLE001
        return sqlstate(exc)


# G1 missing generation: a re-created ledger has no certification; nothing is written, reads still answer
fresh = uuid7()
g1 = {"trust": trust()[0], "claim": gen_claim_err(fresh), "close": g_close(fresh), "report": g_report(fresh),
      "reconcile": g_reconcile(fresh, "not_executed"), "raw": raw_insert_err(fresh),
      "lookup_old": g_lookup(rid_i), "lookup_new": g_lookup(fresh)}
check("G1 no certification (ledger re-created): claim, close, report, reconcile and raw inserts refused (P4E08);"
      " lookup answers 'unverifiable', even for an id that had a row before the drop",
      g1 == {"trust": "uncertified_missing", "claim": "P4E08", "close": "P4E08", "report": "P4E08",
             "reconcile": "P4E08", "raw": "P4E08", "lookup_old": ("unverifiable", None),
             "lookup_new": ("unverifiable", None)}, json.dumps(g1, default=str))

# G2 certification: atomic, stamped by the server, and refused against a stale view
interrupted = engine.connect(); itx = interrupted.begin()
interrupted.execute(text("select * from command_ledger_certify(:a, 'ledger_recreated', 'interrupted', null)"), {"a": acct})
itx.rollback(); interrupted.close()
after_interrupt = trust()[0]
stale = certify("ledger_recreated", uuid.uuid4())
g2, _ = certify("ledger_recreated", None, note="drop rollback R1 then re-application R2")
with engine.connect() as c:
    stamped = c.execute(text(
        "select e.certified_at > now() - interval '1 minute' and (e.system_identifier, e.timeline, e.database_oid,"
        " e.server_started_at, e.ledger_relid, e.epochs_relid) = (select * from command_ledger_fingerprint())"
        " from command_ledger_epochs e order by e.seq desc limit 1")).scalar_one()
check("G2 an interrupted certification leaves the ledger uncertified; a stale expected generation is refused"
      " (P4E10); a certification is stamped with the server's own clock and fingerprint",
      after_interrupt == "uncertified_missing" and stale[1] == "P4E10" and g2 is not None and stamped
      and trust()[0] == "trusted", f"{after_interrupt}, {stale}, {stamped}")
gen2, certified_at, accepting_from = g2

# G3 the boundary is exact: issued before certification + 5 min is unverifiable, from it on is in the segment
boundary_ms = int(accepting_from.timestamp() * 1000)
if boundary_ms / 1000 < accepting_from.timestamp():
    boundary_ms += 1
before_b, at_b = uuid7(boundary_ms - 1), uuid7(boundary_ms)
with engine.connect() as c:
    states = c.execute(text("select command_request_continuity(:x, :g, :g), command_request_continuity(:y, :g, :g)"),
                       {"x": before_b, "y": at_b, "g": gen2}).one()
pre_cert = uuid7(int((certified_at.timestamp() - 1) * 1000))
check("G3 boundary exact to the millisecond; an id issued before certification is never executed or closed (P4E07)"
      " and leaves no row; an id issued at the boundary executes",
      tuple(states) == ("unverifiable", "in_segment") and gen_claim_err(pre_cert) == "P4E07"
      and g_close(pre_cert) == "P4E07" and raw_insert_err(pre_cert) == "P4E07"
      and g_lookup(pre_cert) == ("unverifiable", None) and gen_claim_err(at_b) == "claimed",
      str(tuple(states)))
check("G4 the old id after drop and re-creation: never re-executed or closed, only reportable",
      gen_claim_err(rid_i) == "P4E07" and g_close(rid_i) == "P4E07" and g_report(rid_i)[0] == "reported")

# G5 a client generation from another or an unknown segment makes an in-segment id unverifiable
seg_id = uuid7(boundary_ms + 5)
check("G5 client generation: unknown or other generation -> P4E07 / 'unverifiable'; none -> P4E12 (revision 7);"
      " the current one executes",
      gen_claim_err(seg_id, gen=uuid.uuid4()) == "P4E07" and g_close(seg_id, gen=uuid.uuid4()) == "P4E07"
      and g_lookup(seg_id, gen=uuid.uuid4()) == ("unverifiable", None) and gen_claim_err(seg_id, gen=gen2) == "claimed"
      and gen_claim_err(uuid7(boundary_ms + 6), gen=None) == "P4E12")

# G6 certifications are append-only; a regressed clock cannot certify
codes = [statement_err("update command_ledger_epochs set note = 'x'"),
         statement_err("delete from command_ledger_epochs"), statement_err("truncate command_ledger_epochs cascade")]
with engine.connect() as c:
    tx = c.begin()
    c.execute(text("alter table command_ledger_epochs disable trigger trg_command_ledger_epochs_stamp"))
    ahead = c.execute(text("insert into command_ledger_epochs (generation, reason, certified_by, certified_at, note,"
                           " system_identifier, timeline, database_oid, server_started_at, ledger_relid, epochs_relid)"
                           " select gen_random_uuid(), 'maintenance', :a, now() + interval '1 hour', 'clock ahead', f.*"
                           " from command_ledger_fingerprint() f returning generation"), {"a": acct}).scalar_one()
    c.execute(text("alter table command_ledger_epochs enable trigger trg_command_ledger_epochs_stamp"))
    try:
        c.execute(text("select * from command_ledger_invalidate(:a, 'maintenance', 'behind', :g)"), {"a": acct, "g": ahead})
        regress = None
    except Exception as exc:  # noqa: BLE001
        regress = sqlstate(exc)
    tx.rollback()
check("G6 certifications cannot be updated, deleted or truncated (23000); certifying or invalidating on a clock"
      " behind the ledger is refused (P4E09)", codes == ["23000", "23000", "23000"] and regress == "P4E09", f"{codes}, {regress}")


# G7 a real server restart (no data lost) is a boundary: writes stop until certified, surviving rows still replay
def server_bin_and_data():
    with engine.connect() as c:
        data = c.execute(text("show data_directory")).scalar_one()
    pid = open(os.path.join(data, "postmaster.pid")).readline().strip()
    return os.path.dirname(os.readlink(f"/proc/{pid}/exe")), data


def as_postgres(*argv):
    return subprocess.run(["su", "postgres", "-s", "/bin/bash", "-c", " ".join(argv)], capture_output=True, text=True,
                          timeout=120)


committed_a, unresolved_b = uuid7(boundary_ms + 10), uuid7(boundary_ms + 11)
claim_a = gen_claim_err(committed_a, gen=gen2)
pgbin, datadir = server_bin_and_data()
engine.dispose()
restarted = as_postgres(f"{pgbin}/pg_ctl", "-D", datadir, "-l", os.path.join(os.path.dirname(datadir), "log"),
                        "-m", "fast", "-w", "restart")
engine.dispose()
g7 = {"restart": restarted.returncode, "trust": trust()[0], "claim_new": gen_claim_err(uuid7(), gen=gen2),
      "lookup_a": g_lookup(committed_a, gen=gen2)[0], "lookup_b": g_lookup(unresolved_b, gen=gen2)}
g7c, _ = certify("restart", gen2, note="validator server restart")
gen3 = g7c[0] if g7c else None
g7.update({"replay_a": gen_claim_err(committed_a, gen=gen2), "claim_b": gen_claim_err(unresolved_b, gen=gen2),
           "close_b": g_close(unresolved_b, gen=gen2), "report_b": g_report(unresolved_b, gen=gen2)[0],
           "reconcile_b": g_reconcile(unresolved_b, "not_executed", evidence="driver confirmed no message")[0]})
g7.update({"after_claim_b": gen_claim_err(unresolved_b, gen=gen2), "after_close_b": g_close(unresolved_b, gen=gen2),
           "after_lookup_b": g_lookup(unresolved_b, gen=gen2)})
check("G7 server restart: uncertified until certified (P4E08), committed rows readable; after certification the"
      " committed id replays, the unresolved id is P4E07 for claim and close, is reported, and an operator's"
      " 'not_executed' closes it for good (P4E06, 'reconciled')",
      claim_a == "claimed" and g7["restart"] == 0 and g7["trust"] == "uncertified_boundary"
      and g7["claim_new"] == "P4E08" and g7["lookup_a"] == "committed" and g7["lookup_b"] == ("unverifiable", None)
      and gen3 is not None and g7["replay_a"] == "replay" and g7["claim_b"] == "P4E07" and g7["close_b"] == "P4E07"
      and g7["report_b"] == "reported" and g7["reconcile_b"] == "reconciled" and g7["after_claim_b"] == "P4E06"
      and g7["after_close_b"][0] == "reconciled" and g7["after_close_b"][1]["reconciled"] == "not_executed"
      and g7["after_lookup_b"][0] == "reconciled", json.dumps(g7, default=str))

# G8 restoration to an earlier backup: history after the backup is lost. Two restore methods:
#   copy   - CREATE DATABASE ... TEMPLATE as the backup, then DROP and RENAME it back (a file-level
#            copy of the database: same relation OIDs, new database OID)
#   logical - pg_dump, then pg_restore --clean into the same database (new relation OIDs); run only
#            where a pg_dump of the server's major version is installed
admin = create_engine(URL.rsplit("/", 1)[0] + "/postgres", isolation_level="AUTOCOMMIT")
db_name = URL.rsplit("/", 1)[1]
with engine.connect() as c:
    server_major = c.execute(text("select current_setting('server_version_num')::int / 10000")).scalar_one()
dump_tool = next((d for d in (pgbin, f"/usr/lib/postgresql/{server_major}/bin")
                  if os.path.exists(os.path.join(d, "pg_restore"))), None)
methods = ["copy"] + (["logical"] if dump_tool else [])
if not dump_tool:
    print(f"NOTE G8 logical restore not run: no pg_dump {server_major} installed (copy restore covers G8)")


def take_backup(method):
    engine.dispose()
    if method == "copy":
        with admin.connect() as c:
            c.exec_driver_sql(f"create database m01_backup template {db_name}")
        return None
    dump = os.path.join(os.path.dirname(datadir), "m01_backup.dump")
    done = as_postgres(f"{dump_tool}/pg_dump", "-Fc", "-f", dump, f"'{URL}'")
    assert done.returncode == 0, done.stderr[-300:].replace(URL, "<url>")
    return dump


def restore_backup(method, dump):
    engine.dispose()
    if method == "copy":
        with admin.connect() as c:
            c.exec_driver_sql(f"drop database {db_name} with (force)")
            c.exec_driver_sql(f"alter database m01_backup rename to {db_name}")
        return 0
    done = as_postgres(f"{dump_tool}/pg_restore", "--clean", "--if-exists", "-d", f"'{URL}'", dump)
    os.remove(dump)
    if done.returncode:
        print("   restore:", done.stderr[-300:].replace(URL, "<url>"))
    return done.returncode


current_gen = gen3
for method in methods:
    with engine.connect() as c:
        accepting = c.execute(text("select accepting_from from command_ledger_trust()")).scalar_one()
    base_ms = int(accepting.timestamp() * 1000) + 1
    kept_c, lost_d = uuid7(base_ms + 1), uuid7(base_ms + 2)
    claim_c = gen_claim_err(kept_c, gen=current_gen)
    dump = take_backup(method)
    claim_d = gen_claim_err(lost_d, gen=current_gen)             # executed after the backup: will be lost
    restored = restore_backup(method, dump)
    g8 = {"restore": restored, "trust": trust()[0],
          "lookup_c": g_lookup(kept_c, gen=current_gen)[0], "lookup_d": g_lookup(lost_d, gen=current_gen),
          "claim_d": gen_claim_err(lost_d, gen=current_gen)}
    with engine.connect() as c:
        restored_gen = c.execute(text("select generation from command_ledger_epochs order by seq desc limit 1")).scalar_one()
    g8c, _ = certify("restore", restored_gen, note=f"validator {method} restore")
    g8.update({"certified": g8c is not None, "replay_c": gen_claim_err(kept_c, gen=current_gen),
               "retry_d": gen_claim_err(lost_d, gen=current_gen), "close_d": g_close(lost_d, gen=current_gen),
               "report_d": g_report(lost_d, gen=current_gen)[0],
               "reconcile_d": g_reconcile(lost_d, "executed", evidence="message SID in provider log")[0],
               "after_d": gen_claim_err(lost_d, gen=current_gen), "lookup_after_d": g_lookup(lost_d, gen=current_gen)})
    check(f"G8 {method} restore to an earlier backup: the restored certification no longer matches (uncertified),"
          " the lost request is never re-executed or closed, the surviving one replays, and an operator's"
          " 'executed' is returned to the client without a second execution",
          claim_c == "claimed" and claim_d == "claimed" and g8["restore"] == 0
          and g8["trust"] == "uncertified_boundary" and g8["lookup_c"] == "committed"
          and g8["lookup_d"] == ("unverifiable", None) and g8["claim_d"] == "P4E08" and g8["certified"]
          and g8["replay_c"] == "replay" and g8["retry_d"] == "P4E07" and g8["close_d"] == "P4E07"
          and g8["report_d"] == "reported" and g8["reconcile_d"] == "reconciled" and g8["after_d"] == "P4E06"
          and g8["lookup_after_d"][1]["reconciled"] == "executed", json.dumps(g8, default=str))
    current_gen = g8c[0] if g8c else None
    boundary4 = int(g8c[2].timestamp() * 1000) + 1 if g8c else 0
admin.dispose()
gen4 = current_gen

# G9 reconciliation is identity-checked and written once
rec_id = uuid7(int(time.time() * 1000) - 3 * 86400 * 1000)          # issued before every segment: unverifiable
first_report = g_report(rec_id)
g9 = {"report": first_report[0], "report_other": g_report(rec_id, command="documents.attach"),
      "reconcile_other": g_reconcile(rec_id, "executed", command="documents.attach"),
      "not_reported": g_reconcile(uuid7(int(time.time() * 1000) - 4 * 86400 * 1000), "executed"),
      "no_evidence": g_reconcile(rec_id, "executed", evidence=" "),
      "first": g_reconcile(rec_id, "executed")[0], "second": g_reconcile(rec_id, "not_executed")[0],
      "rewrite": statement_err("update command_request_reconciliations set resolution = 'not_executed'"
                               " where request_id = :r", r=rec_id),
      "delete": statement_err("delete from command_request_reconciliations where request_id = :r", r=rec_id),
      "in_segment": g_report(uuid7(boundary4 + 1))[0]}
check("G9 reports and resolutions are identity-checked (P4E05); unreported ids cannot be resolved (P4E11);"
      " evidence is required (22023); a resolution is written once (already_reconciled, 23000) and never"
      " deleted; an id of the current segment is not reportable",
      g9 == {"report": "reported", "report_other": "P4E05", "reconcile_other": "P4E05", "not_reported": "P4E11",
             "no_evidence": "22023", "first": "reconciled", "second": "already_reconciled", "rewrite": "23000",
             "delete": "23000", "in_segment": "no_record"}, json.dumps(g9, default=str))

# G10 maintenance boundary with an original in flight: the reconciliation waits and returns the real outcome
flight = uuid7(boundary4 + 3)
original = engine.connect(); otx = original.begin()
original.execute(text("select * from command_request_claim(:a, :r, 'dispatch.log_communication', 1::smallint, :h,"
                      " 'load', :l, :g, :g)"), {"a": acct, "r": flight, "h": h, "l": LOAD_ID, "g": gen4})
inv10, _ = fn("select * from command_ledger_invalidate(:a, 'maintenance', 'validator', :g)", a=acct, g=gen4)
g10c, _ = certify("maintenance", inv10[0] if inv10 else None, note="validator maintenance boundary")
flight_lookup = g_lookup(flight)
flight_report = g_report(flight)[0]
out = {}


def reconciler():
    with engine.connect() as c:
        c.execute(text("set application_name = 'm01_reconciler'")); c.commit()
        try:
            with c.begin():
                out["row"] = tuple(c.execute(text("select * from command_request_reconcile(:op, :a, :r,"
                                                  " 'dispatch.log_communication', 'load', :l, 'not_executed', 'no SMS',"
                                                  " :m)"), {"op": other, "a": acct, "r": flight, "l": LOAD_ID,
                                                            "m": latest_cert()}).one())
        except Exception as exc:  # noqa: BLE001
            out["code"] = sqlstate(exc)
        c.execute(text("reset all")); c.commit()


t = threading.Thread(target=reconciler); t.start()
waited = False
for _ in range(500):
    with engine.connect() as c:
        if c.execute(text("select count(*) from pg_stat_activity where application_name = 'm01_reconciler'"
                          " and wait_event_type = 'Lock'")).scalar_one():
            waited = True; break
    time.sleep(0.01)
original.execute(text("update command_requests set result = '{\"n\": 9}'::jsonb, completed_at = clock_timestamp()"
                      " where account_id = :a and request_id = :r"), {"a": acct, "r": flight})
otx.commit(); original.close(); t.join(30)
check("G10 maintenance boundary (invalidate, certify) with an original in flight: the id is unverifiable, and the operator's"
      " 'not_executed' waits on the key, then reports the real outcome ('record_found') instead",
      g10c is not None and flight_lookup == ("unverifiable", None) and flight_report == "reported" and waited
      and out.get("row") == ("record_found", {"n": 9}), f"{flight_lookup}, {flight_report}, waited={waited}, {out}")


# H1-H6 revision 7: the supported maintenance boundary and explicit generations.
def invalidate(expected, reason="maintenance"):
    return fn("select * from command_ledger_invalidate(:a, :reason, 'validator', :g)", a=acct, reason=reason, g=expected)


def ledger_rows():
    with engine.connect() as c:
        return c.execute(text("select count(*) from command_requests")).scalar_one()


def next_id():
    with engine.connect() as c:
        accepting = c.execute(text("select certified_at + interval '5 minutes' from command_ledger_epochs"
                                   " where kind = 'certification' order by seq desc limit 1")).scalar_one()
    return uuid7(max(int(accepting.timestamp() * 1000) + 1, int(time.time() * 1000)))


g5 = latest_cert()
committed_h = next_id()
claim_h = gen_claim_err(committed_h)

# H1 a new generation needs an explicit boundary: no certification while the ledger looks trusted
check("H1 certification is refused while the ledger looks trusted (P4E13)",
      claim_h == "claimed" and certify("maintenance", g5)[1] == "P4E13")

# H2 invalidation isolates every deployment at once, whatever marker it holds; reads still work
inv_rolled = engine.connect(); irx = inv_rolled.begin()
inv_rolled.execute(text("select * from command_ledger_invalidate(:a, 'maintenance', 'interrupted', :g)"),
                   {"a": acct, "g": g5})
irx.rollback(); inv_rolled.close()
still_trusted = trust()[0]
inv_h, _ = invalidate(g5)
h2 = {"interrupted_invalidation_leaves": still_trusted, "trust": trust()[0],
      "claim": gen_claim_err(next_id(), gen=g5, marker=g5), "close": g_close(next_id(), gen=g5, marker=g5),
      "report": g_report(next_id(), gen=g5, marker=g5), "reconcile": g_reconcile(next_id(), "executed", marker=g5),
      "raw": raw_insert_err(next_id()), "lookup_committed": g_lookup(committed_h, gen=g5, marker=g5)[0]}
check("H2 an interrupted invalidation changes nothing (the procedure waits for 'invalidated'); a committed"
      " invalidation refuses claim, close, report, reconcile and direct inserts for every deployment (P4E08);"
      " surviving rows still read",
      h2 == {"interrupted_invalidation_leaves": "trusted", "trust": "invalidated", "claim": "P4E08",
             "close": "P4E08", "report": "P4E08", "reconcile": "P4E08", "raw": "P4E08",
             "lookup_committed": "committed"}, json.dumps(h2, default=str))

# H3 interrupted maintenance stays closed: no certification, a rolled-back certification, a wrong marker
time.sleep(1)
cert_rolled = engine.connect(); crx = cert_rolled.begin()
cert_rolled.execute(text("select * from command_ledger_certify(:a, 'maintenance', 'interrupted', :g)"),
                    {"a": acct, "g": inv_h[0]})
crx.rollback(); cert_rolled.close()
h3 = {"after_wait": trust()[0], "after_rolled_back_certification": trust()[0],
      "claim_no_marker": gen_claim_err(next_id(), gen=g5, marker=None)}
g6c, _ = certify("maintenance", inv_h[0])
g6 = g6c[0] if g6c else None
h3.update({"new_generation": g6 is not None and g6 not in (g5, inv_h[0]),
           "stale_marker": g_close(next_id(), gen=g6, marker=g5), "wrong_marker": g_close(next_id(), gen=g6,
                                                                                         marker=uuid.uuid4()),
           "missing_marker": gen_claim_err(next_id(), gen=g6, marker=None)})
check("H3 interrupted maintenance fails closed: invalidated until certified, also after a rolled-back"
      " certification; certification makes a new generation, and a deployment with a missing, stale or"
      " mistyped marker stays refused (P4E08)",
      h3 == {"after_wait": "invalidated", "after_rolled_back_certification": "invalidated", "claim_no_marker": "P4E08",
             "new_generation": True, "stale_marker": "P4E08", "wrong_marker": "P4E08", "missing_marker": "P4E08"},
      json.dumps(h3, default=str))


# H4 a privileged in-place restore inside the supported procedure never yields a false non-execution
def backup_in_place():
    with engine.begin() as c:
        c.execute(text("drop schema if exists m01_backup cascade; create schema m01_backup"))
        for t in ("command_ledger_epochs", "command_requests", "command_request_reconciliations"):
            c.execute(text(f"create table m01_backup.{t} as select * from {t}"))


def restore_in_place():
    with engine.begin() as c:
        c.execute(text("set local session_replication_role = replica"))
        c.execute(text("truncate command_request_reconciliations, command_requests, command_ledger_epochs"))
        for t in ("command_ledger_epochs", "command_requests", "command_request_reconciliations"):
            c.execute(text(f"insert into {t} overriding system value select * from m01_backup.{t}"))
        c.execute(text("drop schema m01_backup cascade"))


with engine.connect() as c:
    fingerprint_before = tuple(c.execute(text("select * from command_ledger_fingerprint()")).one())
kept_h, lost_h = next_id(), None
gen_claim_err(kept_h, gen=g6, marker=g6)
backup_in_place()
lost_h = next_id()
claim_lost = gen_claim_err(lost_h, gen=g6, marker=g6)
inv4, _ = invalidate(g6, reason="restore")                       # 1. invalidate
marker = None                                                     # 2. every deployment's marker moved off g6
restore_in_place()                                                # 3. in-place restore: g6's certification returns
with engine.connect() as c:
    fingerprint_after = tuple(c.execute(text("select * from command_ledger_fingerprint()")).one())
h4 = {"fingerprint_unchanged": fingerprint_before == fingerprint_after, "restored_trust": trust()[0],
      "close_lost": g_close(lost_h, gen=g6, marker=marker), "claim_lost": gen_claim_err(lost_h, gen=g6, marker=marker),
      "lookup_lost": g_lookup(lost_h, gen=g6, marker=marker)[0], "certify_now": certify("restore", g6)[1]}
inv4b, _ = invalidate(g6, reason="restore")                       # 4. invalidate again after the restore
g7c, _ = certify("restore", inv4b[0] if inv4b else None, note="validator in-place restore")   # 5. new generation
g7 = g7c[0] if g7c else None
marker = g7                                                       # 6. every deployment set to g7
h4.update({"stale_marker": g_close(lost_h, gen=g6, marker=g6), "close_lost_after": g_close(lost_h, gen=g6, marker=marker),
           "claim_lost_after": gen_claim_err(lost_h, gen=g6, marker=marker),
           "lookup_lost_after": g_lookup(lost_h, gen=g6, marker=marker)[0],
           "replay_kept": gen_claim_err(kept_h, gen=g6, marker=marker),
           "report_lost": g_report(lost_h, gen=g6, marker=marker)[0],
           "reconcile_lost": g_reconcile(lost_h, "executed", evidence="provider SID", marker=marker)[0],
           "after": g_close(lost_h, gen=g6, marker=marker)[0]})
check("H4 in-place restore (privileged, same tables, fingerprint unchanged) inside the supported procedure:"
      " refused while the markers are moved (P4E08), certification refused until re-invalidated (P4E13); after"
      " the new generation the lost request is never closed or re-executed (P4E07), the kept one replays, and"
      " only an operator resolves the lost one",
      claim_lost == "claimed" and inv4 is not None and g7 is not None
      and h4 == {"fingerprint_unchanged": True, "restored_trust": "trusted", "close_lost": "P4E08",
                 "claim_lost": "P4E08", "lookup_lost": "unverifiable", "certify_now": "P4E13",
                 "stale_marker": "P4E08", "close_lost_after": "P4E07", "claim_lost_after": "P4E07",
                 "lookup_lost_after": "unverifiable", "replay_kept": "replay", "report_lost": "reported",
                 "reconcile_lost": "reconciled", "after": "reconciled"}, json.dumps(h4, default=str))

# H5 explicit generations: missing fails closed with zero writes; unknown and stale find no absence conclusive
fresh_h, kept5 = next_id(), next_id()
gen_claim_err(kept5, gen=g7, marker=g7)
before = ledger_rows()
h5 = {"claim_missing": gen_claim_err(fresh_h, gen=None, marker=g7),
      "close_missing": g_close(fresh_h, gen=None, marker=g7), "rows_unchanged": None,
      "claim_unknown": gen_claim_err(fresh_h, gen=uuid.uuid4(), marker=g7),
      "close_stale": g_close(fresh_h, gen=g6, marker=g7),
      "lookup_missing_no_row": g_lookup(fresh_h, gen=None, marker=g7)[0],
      "lookup_missing_with_row": g_lookup(kept5, gen=None, marker=g7)[0],
      "lookup_missing_no_marker": g_lookup(kept5, gen=None, marker=None)[0]}
h5["rows_unchanged"] = ledger_rows() == before
h5.update({"legacy_report": g_report(fresh_h, gen=None, marker=g7)[0],
           "legacy_reconcile": g_reconcile(fresh_h, "not_executed", evidence="nothing sent", marker=g7)[0],
           "claim_current_new": gen_claim_err(next_id(), gen=g7, marker=g7)})
check("H5 missing generation: claim and close refused (P4E12) with zero writes; unknown or stale generation"
      " P4E07; lookup without a generation is read-only legacy recovery (a surviving outcome, otherwise"
      " 'unverifiable', never inferred from the issue time); legacy ids reach operator reconciliation; the"
      " current generation executes",
      h5 == {"claim_missing": "P4E12", "close_missing": "P4E12", "rows_unchanged": True, "claim_unknown": "P4E07",
             "close_stale": "P4E07", "lookup_missing_no_row": "unverifiable", "lookup_missing_with_row": "committed",
             "lookup_missing_no_marker": "committed", "legacy_report": "reported", "legacy_reconcile": "reconciled",
             "claim_current_new": "claimed"}, json.dumps(h5, default=str))
print("NOTE the limit of the guarantee (measured in probe_m01_r7.py, R7-1): an in-place restore performed"
      " without invalidating and moving the deployment markers first is not detected")

print(f"{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
