"""LC-01B.3 M-01 revision 8.2 probe: bounded waits during identity arbitration
(design evidence only; disposable cluster, synthetic data).

Runs the same scenarios on the SQL embedded at the reviewed head 5449829
(revision 8.1) and in the working tree (revision 8.2). An original claim stays
uncommitted; a second call with the same (account_id, request_id) then waits
in INSERT ... ON CONFLICT for that transaction. A watchdog cancels any wait
still running after 8 s (57014), so an unbounded wait shows as a cancel.

TO-1  Duplicate claim, caller lock_timeout 0 (the default): must end by the
      5 s bound with 55P03.
TO-2  Close, caller lock_timeout 0: the same.
TO-3  Duplicate claim, caller lock_timeout 125ms (control): the caller's
      setting must govern.

Usage (repository root, inside the disposable-cluster wrapper):
    python docs/architecture/evidence/lc01b3_design/probe_m01_r82_timeout.py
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
REVIEWED = "5449829a3f044ef83c0111aa8263c2ce0530d696"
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
            # Revision 8.2 changes this function's return type, which CREATE OR REPLACE cannot do in place.
            c.exec_driver_sql("drop function if exists command_request_enter_ledger() cascade")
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


def against_uncommitted_original(ledger, action, caller_timeout=None):
    """Original claim left uncommitted; `action` runs in another session with the same id."""
    rid = uuid7(int(time.time() * 1000))
    original = ledger.engine.connect()
    otx = original.begin()
    original.execute(text("select * from command_request_claim(:a, :r, :c, 1::smallint, :h, 'load', 1)"),
                     {"a": ledger.acct, "r": rid, "c": CMD, "h": H})
    out = {}

    def run():
        with ledger.engine.connect() as c:
            c.execute(text("set application_name = 'm01_timeout'")); c.commit()
            out["pid"] = c.execute(text("select pg_backend_pid()")).scalar_one(); c.commit()
            started = time.time()
            try:
                with c.begin():
                    if caller_timeout:
                        c.execute(text(f"set local lock_timeout = '{caller_timeout}'"))
                    out["state"] = action(c, rid)
            except Exception as exc:  # noqa: BLE001
                out["state"] = sqlstate(exc) or repr(exc)[:200]
            out["seconds"] = round(time.time() - started, 3)
            c.execute(text("reset all")); c.commit()

    t = threading.Thread(target=run); t.start()
    deadline = time.time() + 8.0
    while t.is_alive() and time.time() < deadline:
        time.sleep(0.05)
    if t.is_alive():                                   # watchdog: the wait did not end by itself
        with ledger.engine.connect() as c:
            c.execute(text("select pg_cancel_backend(:p)"), {"p": out["pid"]}); c.commit()
    t.join(30)
    otx.rollback(); original.close()
    return out


for label, ref in (("5449829 (revision 8.1)", REVIEWED), ("working tree (revision 8.2)", None)):
    ledger = Ledger(ref)
    ledger.old_boundary()
    out = against_uncommitted_original(ledger, ledger.claim_sql)
    report(f"TO-1 {label}: duplicate claim against an uncommitted original, caller lock_timeout 0, ends by the 5 s bound",
           out.get("state") == "55P03" and out.get("seconds", 99) < 7.5,
           f"returned={out.get('state')!r} after {out.get('seconds')} s (57014 = cancelled by the 8 s watchdog)")
    out = against_uncommitted_original(ledger, ledger.close_sql)
    report(f"TO-2 {label}: close against an uncommitted original, caller lock_timeout 0, ends by the 5 s bound",
           out.get("state") == "55P03" and out.get("seconds", 99) < 7.5,
           f"returned={out.get('state')!r} after {out.get('seconds')} s (57014 = cancelled by the 8 s watchdog)")
    out = against_uncommitted_original(ledger, ledger.claim_sql, caller_timeout="125ms")
    report(f"TO-3 {label}: duplicate claim with the caller's 125ms lock_timeout (control)",
           out.get("state") == "55P03" and out.get("seconds", 99) < 1.0,
           f"returned={out.get('state')!r} after {out.get('seconds')} s")
    ledger.engine.dispose()

print("summary: " + ", ".join(f"{n.split(':')[0]}={v}" for n, v in results))
