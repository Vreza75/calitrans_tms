"""LC-01B.3 M-01 revision 8.1 probe: the close/boundary race (design evidence only;
disposable cluster, synthetic data).

Runs the same scenarios on the SQL embedded at the reviewed head 7889040
(revision 8) and in the working tree (revision 8.1):

RACE-1  The reported defect. A boundary is being recorded (its transaction
        holds SHARE on the ledger); a close for an id issued now arrives,
        waits for the ledger lock, and the boundary commits. The id is now
        before the boundary, so the only correct answer is 'outcome_unknown'.
RACE-2  The same race for a claim (read committed): it must be refused (P4E07).
RACE-3  Snapshot visibility: a REPEATABLE READ transaction whose snapshot
        predates the boundary's commit closes the id.
RACE-4  The same for a claim under REPEATABLE READ.

Usage (repository root, inside the disposable-cluster wrapper):
    python docs/architecture/evidence/lc01b3_design/probe_m01_r81_race.py
"""
from __future__ import annotations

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
REVIEWED = "7889040f195f497fd86ec2cd3a9180f798c564a6"
RECORD_PATH = "docs/architecture/LC_01B3_M01_REQUEST_LEDGER.md"
CMD = "dispatch.log_communication"
H = bytes(32)
results = []


def forward_sql(ref):
    record = (subprocess.run(["git", "show", f"{ref}:{RECORD_PATH}"], check=True, capture_output=True, text=True).stdout
              if ref else open(RECORD_PATH, encoding="utf-8").read())
    after = record[record.index("<!-- m01:forward -->"):]
    start = after.index("```sql\n") + len("```sql\n")
    return after[start:after.index("\n```", start)] + "\n"


def uuid7(at_ms):
    rand = int.from_bytes(os.urandom(10), "big")
    value = (at_ms & ((1 << 48) - 1)) << 80 | 0x7 << 76 | (rand >> 68 & 0xFFF) << 64 | 0b10 << 62 | rand & ((1 << 62) - 1)
    return uuid.UUID(int=value)


def sqlstate(exc):
    while exc is not None:
        code = getattr(getattr(exc, "orig", None), "pgcode", None) or getattr(exc, "pgcode", None)
        if code:
            return code
        exc = exc.__cause__ or exc.__context__
    return None


class Ledger:
    def __init__(self, ref):
        reset_scratch_schema(URL)
        reset_scratch_data(URL)
        self.engine = create_engine(URL)
        tag = uuid.uuid4().hex[:8]
        with self.engine.begin() as c:
            c.exec_driver_sql("drop table if exists command_request_resolutions, command_requests,"
                              " command_ledger_boundaries cascade")
            self.acct = c.execute(text("insert into app_users (email, display_name, password_hash, role) values"
                                       " (:e, 'Ledger', 'x', 'dispatcher') returning id"),
                                  {"e": f"ledger-{tag}@example.test"}).scalar_one()
            self.mgr = c.execute(text("insert into app_users (email, display_name, password_hash, role) values"
                                      " (:e, 'Manager', 'x', 'manager') returning id"),
                                 {"e": f"manager-{tag}@example.test"}).scalar_one()
        with self.engine.begin() as c:
            c.exec_driver_sql(forward_sql(ref))

    def old_boundary(self):
        """History starts an hour ago, so an id issued now is after the current boundary."""
        with self.engine.begin() as c:
            c.execute(text("set local session_replication_role = replica"))
            c.execute(text("delete from command_ledger_boundaries"))
            c.execute(text("insert into command_ledger_boundaries (recorded_at, reason, note) values"
                           " (now() - interval '1 hour', 'ledger_created', 'probe')"))

    def persisted(self, rid):
        with self.engine.connect() as c:
            row = c.execute(text("select kind, result from command_requests where request_id = :r"), {"r": rid}).first()
        return tuple(row) if row else None

    def close_sql(self, c, rid):
        return c.execute(text("select request_state from command_request_close(:a, :r, :c, 'load', 1)"),
                         {"a": self.acct, "r": rid, "c": CMD}).scalar_one()

    def claim_sql(self, c, rid):
        state = c.execute(text("select request_state from command_request_claim(:a, :r, :c, 1::smallint, :h, 'load', 1)"),
                          {"a": self.acct, "r": rid, "c": CMD, "h": H}).scalar_one()
        c.execute(text("update command_requests set result = '{\"n\": 1}'::jsonb, completed_at = clock_timestamp()"
                       " where request_id = :r and kind = 'command'"), {"r": rid})
        return state

    def race(self, action, rid, commit=True):
        """Boundary transaction open (SHARE held) -> action waits for the ledger lock -> boundary commits."""
        holder = self.engine.connect()
        htx = holder.begin()
        holder.execute(text("select * from command_ledger_record_boundary(:o, 'restore', 'probe race')"), {"o": self.mgr})
        out = {}

        def run():
            with self.engine.connect() as c:
                c.execute(text("set application_name = 'm01_race'")); c.commit()
                try:
                    with c.begin():
                        out["state"] = action(c, rid)
                except Exception as exc:  # noqa: BLE001
                    out["state"] = sqlstate(exc)
                c.execute(text("reset all")); c.commit()

        t = threading.Thread(target=run); t.start()
        waited = False
        for _ in range(500):
            with self.engine.connect() as c:
                if c.execute(text("select count(*) from pg_stat_activity where application_name = 'm01_race'"
                                  " and wait_event_type = 'Lock'")).scalar_one():
                    waited = True; break
            time.sleep(0.01)
        (htx.commit if commit else htx.rollback)()
        holder.close(); t.join(30)
        return out.get("state"), waited

    def repeatable_read(self, action, rid):
        """The caller's snapshot is taken before the boundary commits."""
        with self.engine.connect() as c:
            c.execute(text("set application_name = 'm01_rr'")); c.commit()
            tx = c.begin()
            c.execute(text("set transaction isolation level repeatable read"))
            c.execute(text("select 1 from app_users limit 1"))           # snapshot taken here
            with self.engine.begin() as b:
                b.execute(text("select * from command_ledger_record_boundary(:o, 'restore', 'probe rr')"), {"o": self.mgr})
            try:
                state = action(c, rid)
                tx.commit()
            except Exception as exc:  # noqa: BLE001
                tx.rollback()
                state = sqlstate(exc)
        return state


def report(name, meets, detail):
    results.append((name, "MEETS" if meets else "FAILS"))
    print(f"{'MEETS' if meets else 'FAILS'} {name}  [{detail}]")


for label, ref in (("7889040 (revision 8)", REVIEWED), ("working tree (revision 8.1)", None)):
    ledger = Ledger(ref)
    ledger.old_boundary()
    rid = uuid7(int(time.time() * 1000))
    state, waited = ledger.race(ledger.close_sql, rid)
    kept = ledger.persisted(rid)
    report(f"RACE-1 {label}: close waiting on a boundary that commits must not answer 'closed'",
           state == "outcome_unknown" and kept and kept[1].get("outcome") == "unknown",
           f"waited={waited}, returned={state!r}, persisted={kept}")

    ledger.old_boundary()
    rid = uuid7(int(time.time() * 1000))
    state, waited = ledger.race(ledger.claim_sql, rid)
    report(f"RACE-2 {label}: claim waiting on a boundary that commits must be refused",
           state == "P4E07" and ledger.persisted(rid) is None, f"waited={waited}, returned={state!r}")

    ledger.old_boundary()
    rid = uuid7(int(time.time() * 1000))
    state = ledger.repeatable_read(ledger.close_sql, rid)
    kept = ledger.persisted(rid)
    report(f"RACE-3 {label}: REPEATABLE READ close with a pre-boundary snapshot must not answer 'closed'",
           state != "closed", f"returned={state!r}, persisted={kept}")

    ledger.old_boundary()
    rid = uuid7(int(time.time() * 1000))
    state = ledger.repeatable_read(ledger.claim_sql, rid)
    report(f"RACE-4 {label}: REPEATABLE READ claim with a pre-boundary snapshot must not execute",
           state != "claimed", f"returned={state!r}, persisted={ledger.persisted(rid)}")
    ledger.engine.dispose()

print("summary: " + ", ".join(f"{n.split(':')[0]}={v}" for n, v in results))
