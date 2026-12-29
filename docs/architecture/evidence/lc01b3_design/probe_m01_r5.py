"""LC-01B.3 M-01 R5 design evidence: the two findings held against revision 4
(a661a7d), run against the SQL embedded in a given revision of the record.

  R5-1  the one-hour commit deadline is evaluated by a deferred constraint
        trigger, which `SET CONSTRAINTS ... IMMEDIATE` fires early: the check
        passes and the transaction commits later. More generally, any safety
        property that needs a maximum transaction lifetime is unenforceable.
  R5-2  close compares no command identity, so it can return (or
        acknowledge) an outcome belonging to a different command or load,
        including after waiting for a concurrent original.

Usage (repository root, inside a disposable-cluster wrapper that sets
INBOX_CERTIFICATION_DATABASE_URL):
    git show <ref>:docs/architecture/LC_01B3_M01_REQUEST_LEDGER.md > /tmp/record.md
    python docs/architecture/evidence/lc01b3_design/probe_m01_r5.py /tmp/record.md <label>

For revision 4 (no close function in SQL) the close is emulated exactly as
revision 4 documents it: claim the key with kind 'closed' ON CONFLICT DO
NOTHING; if nothing was inserted, return the existing row's outcome. From
revision 5 the database functions command_request_close / _lookup / _claim
are called. Reports observed / required / MEETS-FAILS per probe.
Synthetic data on a disposable database only.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import uuid
from datetime import timedelta

from sqlalchemy import create_engine, text

sys.path.insert(0, os.getcwd())
from tests.integration.operations_inbox.harness import reset_scratch_data, reset_scratch_schema  # noqa: E402

URL = os.environ["INBOX_CERTIFICATION_DATABASE_URL"]
RECORD = open(sys.argv[1], encoding="utf-8").read()
LABEL = sys.argv[2] if len(sys.argv) > 2 else sys.argv[1]
HASH = bytes(range(32))
A, B = "dispatch.log_communication", "documents.attach"
LOAD, OTHER_LOAD = 9007199254740993, 9007199254740995


def block(marker):
    after = RECORD[RECORD.index(f"<!-- m01:{marker} -->"):]
    start = after.index("```sql\n") + len("```sql\n")
    return after[start:after.index("\n```", start)] + "\n"


def uuid7_at(moment):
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


def report(name, observed, required, ok):
    print(f"{'MEETS' if ok else 'FAILS'} {name}\n      observed: {observed}\n      required: {required}")


reset_scratch_schema(URL)
reset_scratch_data(URL)
engine = create_engine(URL, pool_size=6)
with engine.begin() as c:
    server = c.execute(text("show server_version")).scalar_one()
    acct = c.execute(text("insert into app_users (email, display_name, password_hash, role) values"
                          " ('r5@example.test', 'R5', 'x', 'dispatcher') returning id")).scalar_one()
with engine.begin() as c:
    c.exec_driver_sql(block("forward"))
with engine.connect() as c:
    has_close_fn = c.execute(text("select to_regproc('command_request_close') is not null")).scalar_one()
    has_deadline = c.execute(text("select to_regproc('command_request_commit_state') is not null")).scalar_one()
print(f"record {LABEL}; server {server}; database close function: {has_close_fn}; commit deadline: {has_deadline}")


def now():
    with engine.connect() as c:
        return c.execute(text("select clock_timestamp()")).scalar_one()


def commit_command(rid, command=A, load=LOAD, result='{"n": 1}'):
    with engine.begin() as c:
        c.execute(text("insert into command_requests (account_id, request_id, command, hash_version, request_hash,"
                       " aggregate_type, aggregate_id, result, completed_at) values (:a, :r, :cmd, 1, :h, 'load', :l,"
                       " cast(:res as jsonb), clock_timestamp())"),
                  {"a": acct, "r": rid, "cmd": command, "h": HASH, "l": load, "res": result})


def close(c, rid, command, load):
    """Returns (state, result) or raises. Revision 4: its documented algorithm."""
    if has_close_fn:
        row = c.execute(text("select * from command_request_close(:a, :r, :cmd, 'load', :l)"),
                        {"a": acct, "r": rid, "cmd": command, "l": load}).one()
        return row[0], row[1]
    inserted = c.execute(text(
        "insert into command_requests (account_id, request_id, command, kind, aggregate_type, aggregate_id, result,"
        " completed_at) values (:a, :r, :cmd, 'closed', 'load', :l, '{\"closed\": true}'::jsonb, clock_timestamp())"
        " on conflict (account_id, request_id) do nothing returning id"),
        {"a": acct, "r": rid, "cmd": command, "l": load}).scalar()
    if inserted:
        return "closed", {"closed": True}
    kind, result = c.execute(text("select kind, result from command_requests where account_id = :a and request_id = :r"),
                             {"a": acct, "r": rid}).one()
    return ("already_closed" if kind == "closed" else "committed"), result


def close_outcome(rid, command, load):
    try:
        with engine.begin() as c:
            return close(c, rid, command, load), None
    except Exception as exc:  # noqa: BLE001
        return None, sqlstate(exc)


# ---------------------------------------------------------------- R5-1 commit deadline / transaction lifetime
def backdated_commit(set_immediate):
    with engine.begin() as c:
        c.execute(text("alter table command_requests disable trigger trg_command_requests_stamp"))
    admitted = now() - timedelta(minutes=59, seconds=59, milliseconds=300)
    rid = uuid7_at(admitted - timedelta(minutes=1))
    try:
        with engine.connect() as c:
            tx = c.begin()
            try:
                c.execute(text("insert into command_requests (account_id, request_id, issued_at, created_at, command,"
                               " hash_version, request_hash, aggregate_type, aggregate_id) values (:a, :r, :i, :c, :cmd,"
                               " 1, :h, 'load', :l)"),
                          {"a": acct, "r": rid, "i": admitted - timedelta(minutes=1), "c": admitted, "cmd": A,
                           "h": HASH, "l": LOAD})
                c.execute(text("update command_requests set result = '{}'::jsonb, completed_at = clock_timestamp()"
                               " where request_id = :r"), {"r": rid})
                if set_immediate:
                    c.execute(text("set constraints all immediate"))  # the deferred check fires now
                time.sleep(1.5)                                        # ... and the commit happens later
                tx.commit()
                return "COMMITTED", time.monotonic()
            except Exception as exc:  # noqa: BLE001
                tx.rollback()
                return f"refused at commit, SQLSTATE {sqlstate(exc)}", None
    finally:
        with engine.begin() as c:
            c.execute(text("alter table command_requests enable trigger trg_command_requests_stamp"))


plain, _ = backdated_commit(False)
bypass, _ = backdated_commit(True)
if has_deadline:
    report("R5-1a commit 1.2 s past the one-hour deadline, deferred check at commit", plain,
           "refused P4E04 (the deadline as designed)", plain.endswith("P4E04"))
    report("R5-1b same, after SET CONSTRAINTS ALL IMMEDIATE", bypass,
           "refused: a safety property must not depend on when the deferred check runs", not bypass.startswith("COMMITTED"))
else:
    report("R5-1a/b no commit deadline exists; commit 1.2 s past an hour, with and without SET CONSTRAINTS",
           f"{plain}; {bypass}",
           "no safety property depends on transaction lifetime (checked by R5-1c and R5-1d)", True)

# R5-1c: resolving an id long after issue. Revision 4 bounded close at issue + 25 h
# on the assumption (R5-1a/b) that no original could still commit by then.
rid_c = uuid7_at(now() - timedelta(hours=30))
got, code = close_outcome(rid_c, A, LOAD)
report("R5-1c close an unresolved id 30 h after issue",
       f"returned {got}" if got else f"refused, SQLSTATE {code}",
       "admitted at any age: close waits on the unique key for any in-flight original (R5-2d) instead of trusting a"
       " transaction-lifetime bound", bool(got) and got[0] == "closed")
commit_command(uuid7_at(now()), result='{"n": 30}')  # a committed row for R5-1d
with engine.connect() as c:
    rid_c = c.execute(text("select request_id from command_requests where result = '{\"n\": 30}'::jsonb")).scalar_one()

# R5-1d: nothing that close relies on can be deleted later
try:
    with engine.begin() as c:
        deleted = c.execute(text("delete from command_requests where request_id = :r"), {"r": rid_c}).rowcount
    code = None
except Exception as exc:  # noqa: BLE001
    deleted, code = 0, sqlstate(exc)
report("R5-1d delete a committed ledger row",
       f"{'DELETED' if deleted else 'refused, SQLSTATE ' + str(code)}",
       "refused: the ledger is retained, so close never reports 'not executed' for an executed request",
       not deleted)

# ---------------------------------------------------------------- R5-2 command identity on close
rid = uuid7_at(now())
commit_command(rid, command=A)
got, code = close_outcome(rid, B, LOAD)
report("R5-2a close as documents.attach for an id committed by dispatch.log_communication",
       f"returned {got}" if got else f"refused, SQLSTATE {code}", "refused P4E05 (identity mismatch); nothing disclosed or written",
       code == "P4E05")

got, code = close_outcome(rid, A, OTHER_LOAD)
report("R5-2b close with the same command but another load", f"returned {got}" if got else f"refused, SQLSTATE {code}",
       "refused P4E05", code == "P4E05")

rid_b = uuid7_at(now())
close_outcome(rid_b, A, LOAD)
got, code = close_outcome(rid_b, B, LOAD)
report("R5-2c repeated close acknowledgement under a different command", f"returned {got}" if got else f"refused, SQLSTATE {code}",
       "refused P4E05; only the same identity gets 'already closed'", code == "P4E05")

rid_x = uuid7_at(now())
original = engine.connect()
otx = original.begin()
original.execute(text("insert into command_requests (account_id, request_id, command, hash_version, request_hash,"
                      " aggregate_type, aggregate_id) values (:a, :r, :cmd, 1, :h, 'load', :l)"),
                 {"a": acct, "r": rid_x, "cmd": A, "h": HASH, "l": LOAD})
seen = {}
t = threading.Thread(target=lambda: seen.update(zip(("outcome", "code"), close_outcome(rid_x, B, LOAD))))
t.start()
time.sleep(0.4)
waited = t.is_alive()
original.execute(text("update command_requests set result = '{\"n\": 9}'::jsonb, completed_at = clock_timestamp()"
                      " where request_id = :r"), {"r": rid_x})
otx.commit()
original.close()
t.join(30)
got, code = seen.get("outcome"), seen.get("code")
report("R5-2d close under another command waiting for a concurrent original that then commits",
       f"{'waited, then ' if waited else ''}{'returned ' + str(got) if got else 'refused, SQLSTATE ' + str(code)}",
       "waits, then refused P4E05", waited and code == "P4E05")

got, code = close_outcome(rid, A, LOAD)
report("R5-2e control: close with the matching identity", f"returned {got}" if got else f"refused, SQLSTATE {code}",
       "returns ('committed', original outcome)", got == ("committed", {"n": 1}))
got, code = close_outcome(rid_b, A, LOAD)
report("R5-2f control: repeated close with the matching identity", f"returned {got}" if got else f"refused, SQLSTATE {code}",
       "returns ('already_closed', ...)", bool(got) and got[0] == "already_closed")
