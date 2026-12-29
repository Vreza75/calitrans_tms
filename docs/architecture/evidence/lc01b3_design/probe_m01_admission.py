"""LC-01B.3 M-01 design evidence: claim-admission, commit-deadline and
unresolved-identity probes, run against the SQL embedded in a given revision
of LC_01B3_M01_REQUEST_LEDGER.md.

Usage (repository root, inside a disposable-cluster wrapper that sets
INBOX_CERTIFICATION_DATABASE_URL):
    git show <ref>:docs/architecture/LC_01B3_M01_REQUEST_LEDGER.md > /tmp/record.md
    python docs/architecture/evidence/lc01b3_design/probe_m01_admission.py /tmp/record.md <label>

For each probe it prints what was observed, what the design requires, and
MEETS / FAILS / N-A. It reports; it does not stop at the first failure.
Synthetic data on a disposable database only; never point it at production.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta

from sqlalchemy import create_engine, text

sys.path.insert(0, os.getcwd())
from tests.integration.operations_inbox.harness import reset_scratch_data, reset_scratch_schema  # noqa: E402

URL = os.environ["INBOX_CERTIFICATION_DATABASE_URL"]
RECORD = open(sys.argv[1], encoding="utf-8").read()
LABEL = sys.argv[2] if len(sys.argv) > 2 else sys.argv[1]
HASH = bytes(range(32))


def block(marker: str) -> str:
    after = RECORD[RECORD.index(f"<!-- m01:{marker} -->"):]
    start = after.index("```sql\n") + len("```sql\n")
    return after[start:after.index("\n```", start)] + "\n"


def uuid7_at(moment: datetime) -> uuid.UUID:
    ms = int(moment.timestamp() * 1000)
    rand = int.from_bytes(os.urandom(10), "big")
    return uuid.UUID(int=(ms & ((1 << 48) - 1)) << 80 | 0x7 << 76 | (rand >> 68 & 0xFFF) << 64
                     | 0b10 << 62 | rand & ((1 << 62) - 1))


def sqlstate(exc):
    while exc is not None:
        code = getattr(getattr(exc, "orig", None), "pgcode", None) or getattr(exc, "pgcode", None)
        if code:
            return code
        exc = exc.__cause__ or exc.__context__
    return None


def report(name, observed, required, verdict):
    print(f"{verdict:5} {name}\n      observed: {observed}\n      required: {required}")


reset_scratch_schema(URL)
reset_scratch_data(URL)
engine = create_engine(URL, pool_size=6)
with engine.begin() as c:
    server = c.execute(text("show server_version")).scalar_one()
    acct = c.execute(text("insert into app_users (email, display_name, password_hash, role) values"
                          " ('probe@example.test', 'Probe', 'x', 'dispatcher') returning id")).scalar_one()
with engine.begin() as c:
    c.exec_driver_sql(block("forward"))
with engine.connect() as c:
    has_kind = c.execute(text("select count(*) from information_schema.columns where table_name = 'command_requests'"
                              " and column_name = 'kind'")).scalar_one() == 1
    has_deadline = c.execute(text("select to_regproc('command_request_commit_state') is not null")).scalar_one()
print(f"record {LABEL}; server {server}; closed claims: {has_kind}; commit deadline: {has_deadline}")


def db_now():
    with engine.connect() as c:
        return c.execute(text("select clock_timestamp()")).scalar_one()


def claim(c, request_id, *, kind=None, complete=True):
    cols = "account_id, request_id, command"
    vals = ":a, :r, 'dispatch.log_communication'"
    params = {"a": acct, "r": request_id}
    if kind == "closed":
        cols += ", kind"; vals += ", 'closed'"
        if complete:
            cols += ", result, completed_at"; vals += ", '{\"closed\": true}'::jsonb, clock_timestamp()"
    else:
        cols += ", hash_version, request_hash"; vals += ", 1, :h"; params["h"] = HASH
        if complete:
            cols += ", result, completed_at"; vals += ", '{\"n\": 1}'::jsonb, clock_timestamp()"
    return c.execute(text(f"insert into command_requests ({cols}) values ({vals})"
                          " on conflict (account_id, request_id) do nothing returning id"), params).scalar()


# A. Authorized before expiry, claim reached after expiry -------------------------
with engine.connect() as c:
    tx = c.begin()
    start = c.execute(text("select clock_timestamp()")).scalar_one()
    rid = uuid7_at(start - timedelta(hours=24) + timedelta(milliseconds=150))
    c.execute(text("select id from app_users where id = :a for share"), {"a": acct})
    time.sleep(0.35)
    try:
        claim(c, rid); code = None
        created, issued = c.execute(text("select created_at, issued_at from command_requests where request_id = :r"),
                                    {"r": rid}).one()
        tx.commit()
        observed = f"claim ACCEPTED; created_at - issued_at = {created - issued}"
    except Exception as exc:  # noqa: BLE001
        code = sqlstate(exc); tx.rollback()
        observed = f"claim refused, SQLSTATE {code}"
report("A  authorized before expiry, claim after expiry", observed, "refused P4E01 (request_expired)",
       "MEETS" if code == "P4E01" else "FAILS")

# B. Admitted before expiry, completed after it (within the deadline) ------------
with engine.connect() as c:
    tx = c.begin()
    start = c.execute(text("select clock_timestamp()")).scalar_one()
    rid_b = uuid7_at(start - timedelta(hours=24) + timedelta(milliseconds=400))
    try:
        cid = claim(c, rid_b, complete=False)
        time.sleep(0.6)
        c.execute(text("update command_requests set result = '{\"n\": 2}'::jsonb, completed_at = clock_timestamp()"
                       " where id = :i"), {"i": cid})
        tx.commit(); code = None; observed = "committed (completion 0.6 s after admission, past issue + 24 h)"
    except Exception as exc:  # noqa: BLE001
        code = sqlstate(exc); tx.rollback(); observed = f"refused, SQLSTATE {code}"
report("B  admitted before expiry, completed after it", observed, "commits", "MEETS" if code is None else "FAILS")

# C. Expired id whose row still exists, presented again ---------------------------
with engine.connect() as c:
    tx = c.begin()
    try:
        won = claim(c, rid_b); tx.commit(); code = None
        observed = f"no error; insert returned {'a row' if won else 'nothing'} (replay lookup would follow)"
    except Exception as exc:  # noqa: BLE001
        code = sqlstate(exc); tx.rollback(); observed = f"refused, SQLSTATE {code}"
report("C  expired id with retained row, presented again", observed,
       "refused P4E01 before any conflict lookup", "MEETS" if code == "P4E01" else "FAILS")

# D. Admitted claim that commits more than one hour after admission ---------------
with engine.begin() as c:
    c.execute(text("alter table command_requests disable trigger trg_command_requests_stamp"))
admitted = db_now() - timedelta(hours=2)
rid_d = uuid7_at(admitted - timedelta(hours=1))
with engine.connect() as c:
    tx = c.begin()
    try:
        c.execute(text("insert into command_requests (account_id, request_id, issued_at, created_at, command,"
                       " hash_version, request_hash, result, completed_at) values (:a, :r, :i, :c,"
                       " 'dispatch.log_communication', 1, :h, '{}'::jsonb, clock_timestamp())"),
                  {"a": acct, "r": rid_d, "i": admitted - timedelta(hours=1), "c": admitted, "h": HASH})
        tx.commit(); code = None; observed = "COMMITTED two hours after its admission instant"
    except Exception as exc:  # noqa: BLE001
        code = sqlstate(exc); tx.rollback(); observed = f"refused at commit, SQLSTATE {code}"
with engine.begin() as c:
    c.execute(text("alter table command_requests enable trigger trg_command_requests_stamp"))
report("D  admitted claim committing 2 h after admission (admission simulated by backdating)", observed,
       "refused P4E04 (request_commit_deadline): every row commits by issue + 25 h",
       "MEETS" if code == "P4E04" else "FAILS")

# E. Recovery while the original is still in flight -------------------------------
rid_e = uuid7_at(db_now())
original = engine.connect(); otx = original.begin()
claim(original, rid_e, complete=False)  # admitted, not yet committed
seen = {}


def recover():
    with engine.connect() as c:
        with c.begin():
            if has_kind:
                seen["closed_row"] = claim(c, rid_e, kind="closed")  # waits on the unique key
            seen["row"] = c.execute(text("select result from command_requests where account_id = :a and request_id = :r"),
                                    {"a": acct, "r": rid_e}).scalar()


rec = threading.Thread(target=recover); rec.start(); time.sleep(0.3)
during = rec.is_alive()
original.execute(text("update command_requests set result = '{\"n\": 3}'::jsonb, completed_at = clock_timestamp()"
                      " where account_id = :a and request_id = :r"), {"a": acct, "r": rid_e})
otx.commit(); original.close(); rec.join(30)
if has_kind:
    observed = (f"close {'waited' if during else 'did not wait'} for the in-flight original, then returned "
                f"{'its committed outcome' if seen.get('row') == {'n': 3} and not seen.get('closed_row') else seen}")
    verdict = "MEETS" if during and seen.get("row") == {"n": 3} and not seen.get("closed_row") else "FAILS"
else:
    observed = ("no close operation; a read-only lookup cannot see the uncommitted original and reports no outcome. "
                "Taking an 'intentional new action' now would execute twice once the original commits")
    verdict = "FAILS"
report("E  recovery while the original request is still in flight", observed,
       "recovery serializes with the original and returns one definitive answer (outcome or closed)", verdict)

# F. Original arriving after the id was closed -------------------------------------
if has_kind:
    rid_f = uuid7_at(db_now())
    with engine.begin() as c:
        closed = claim(c, rid_f, kind="closed")
    with engine.begin() as c:
        won = claim(c, rid_f)
        kind = c.execute(text("select kind from command_requests where account_id = :a and request_id = :r"),
                         {"a": acct, "r": rid_f}).scalar_one()
    observed = f"close {'recorded' if closed else 'not recorded'}; late original claim {'WON' if won else 'conflicted'}; row kind {kind}"
    report("F  original arriving after its id was closed", observed,
           "late original cannot claim (the application refuses 409 request_closed, zero writes)",
           "MEETS" if closed and not won and kind == "closed" else "FAILS")
else:
    report("F  original arriving after its id was closed", "no close operation in this revision",
           "late original cannot claim", "N-A")

# G. Close window and commit-deadline boundaries (pure predicates) -----------------
if has_kind and has_deadline:
    with engine.connect() as c:
        t0 = db_now()
        got = tuple(c.execute(text(
            "select command_request_close_window_state(:i, :i + interval '25 hours'),"
            " command_request_close_window_state(:i, :i + interval '25 hours' + interval '1 millisecond'),"
            " command_request_commit_state(:i, :i + interval '1 hour'),"
            " command_request_commit_state(:i, :i + interval '1 hour' + interval '1 millisecond'),"
            " command_request_window_state(:i, :i + interval '24 hours' + interval '1 millisecond')"), {"i": t0}).one())
    want = ("valid", "request_expired", "valid", "request_commit_deadline", "request_expired")
    report("G  close until issue + 25 h; commit until admission + 1 h; command claim until issue + 24 h (inclusive)",
           str(got), str(want), "MEETS" if got == want else "FAILS")
else:
    report("G  close-window and commit-deadline boundaries", "predicates not present in this revision",
           "inclusive bounds", "N-A")
