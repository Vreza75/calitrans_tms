"""LC-01B.3 M-01 R7 probes (design evidence only; disposable cluster, synthetic data).

Runs the SQL embedded in two revisions of the record on a disposable PostgreSQL:
the reviewed head 6a7b0ce (revision 6) and cc6f98f (revision 7, superseded by revision 8).

R7-1 (P2-01, in-place restoration): certify, commit A, take a data backup,
commit B (its SMS is sent), then restore the backup in place with a privileged
session (session_replication_role = replica, TRUNCATE and re-insert into the
same tables). Nothing in the instance fingerprint changes.
  * 6a7b0ce: the ledger stays trusted and close answers "closed" for B, which
    executed: a false non-execution conclusion (the finding).
  * revision 7, procedure skipped: the same (the documented limit of the
    guarantee: in-place restoration is supported only inside the boundary).
  * revision 7, supported procedure (invalidate, move the deployment marker,
    restore, invalidate again, certify, set the marker): B is never closed or
    re-executed, A replays, and only an operator resolves B.
R7-2 (P2-02, missing generation): a claim with no request generation.
  * 6a7b0ce: executes (the generation is inferred from the issue time).
  * revision 7: refused (P4E12); lookup gives read-only legacy recovery.

Usage (repository root, inside the disposable-cluster wrapper):
    python docs/architecture/evidence/lc01b3_design/probe_m01_r7.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid

from sqlalchemy import create_engine, text

sys.path.insert(0, os.getcwd())
from tests.integration.operations_inbox.harness import reset_scratch_data, reset_scratch_schema  # noqa: E402

URL = os.environ["INBOX_CERTIFICATION_DATABASE_URL"]
REVIEWED = "6a7b0cec38955fdc575606ee52f9780ee4f7b639"
R7_HEAD = "cc6f98f968c34e347148b9d3a50abbbc954e3751"   # revision 7 as delivered (the working tree is revision 8)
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
    """One disposable ledger built from one revision's forward SQL."""

    def __init__(self, ref):
        self.r7 = ref != REVIEWED
        reset_scratch_schema(URL)
        reset_scratch_data(URL)
        self.engine = create_engine(URL)
        tag = uuid.uuid4().hex[:8]
        with self.engine.begin() as c:
            # The scratch reset keeps app_users, so the old ledger tables (which reference it) go first.
            c.exec_driver_sql("drop table if exists command_request_reconciliations, command_requests,"
                              " command_ledger_epochs cascade")
            self.acct = c.execute(text("insert into app_users (email, display_name, password_hash, role) values"
                                       " (:e, 'Ledger', 'x', 'dispatcher') returning id"),
                                  {"e": f"ledger-{tag}@example.test"}).scalar_one()
            self.operator = c.execute(text("insert into app_users (email, display_name, password_hash, role) values"
                                           " (:e, 'Manager', 'x', 'manager') returning id"),
                                      {"e": f"manager-{tag}@example.test"}).scalar_one()
        with self.engine.begin() as c:
            c.exec_driver_sql(forward_sql(ref))

    def call(self, sql, **params):
        try:
            with self.engine.begin() as c:
                return tuple(c.execute(text(sql), params).one())
        except Exception as exc:  # noqa: BLE001
            return sqlstate(exc)

    def trust(self):
        return self.call("select trust_state from command_ledger_trust()")[0]

    def certify(self, expected):
        return self.call("select * from command_ledger_certify(:o, 'restore', 'probe', :g)", o=self.operator, g=expected)

    def invalidate(self, expected):
        return self.call("select * from command_ledger_invalidate(:o, 'restore', 'probe', :g)", o=self.operator, g=expected)

    def latest(self):
        return self.call("select generation from command_ledger_epochs order by seq desc limit 1")[0]

    def claim(self, rid, gen, marker=None):
        args = "(:a, :r, :c, 1::smallint, :h, 'load', 1, :g" + (", :m)" if self.r7 else ")")
        try:
            with self.engine.begin() as c:
                row = tuple(c.execute(text("select * from command_request_claim" + args),
                                      {"a": self.acct, "r": rid, "c": CMD, "h": H, "g": gen, "m": marker}).one())
                if row[0] == "claimed":
                    c.execute(text("update command_requests set result = '{\"sms\": \"sent\"}'::jsonb,"
                                   " completed_at = clock_timestamp() where id = :i"), {"i": row[1]})
                return row[0]
        except Exception as exc:  # noqa: BLE001
            return sqlstate(exc)

    def close(self, rid, gen, marker=None):
        args = "(:a, :r, :c, 'load', 1, :g" + (", :m)" if self.r7 else ")")
        row = self.call("select * from command_request_close" + args, a=self.acct, r=rid, c=CMD, g=gen, m=marker)
        return row if isinstance(row, str) else row[0]

    def lookup(self, rid, gen, marker=None):
        args = "(:a, :r, :c, 'load', 1, :g" + (", :m)" if self.r7 else ")")
        row = self.call("select * from command_request_lookup" + args, a=self.acct, r=rid, c=CMD, g=gen, m=marker)
        return row if isinstance(row, str) else row[0]

    def backup(self):
        with self.engine.begin() as c:
            c.execute(text("drop schema if exists m01_backup cascade; create schema m01_backup"))
            for t in ("command_ledger_epochs", "command_requests", "command_request_reconciliations"):
                c.execute(text(f"create table m01_backup.{t} as select * from {t}"))

    def restore_in_place(self):
        """A privileged in-place data restore: triggers off, same tables, same instance."""
        with self.engine.begin() as c:
            c.execute(text("set local session_replication_role = replica"))
            c.execute(text("truncate command_request_reconciliations, command_requests, command_ledger_epochs"))
            for t in ("command_ledger_epochs", "command_requests", "command_request_reconciliations"):
                c.execute(text(f"insert into {t} overriding system value select * from m01_backup.{t}"))
            c.execute(text("drop schema m01_backup cascade"))

    def dispose(self):
        self.engine.dispose()


def report(name, verdict, detail):
    results.append((name, verdict))
    print(f"{verdict:6} {name}  [{detail}]")


def lost_history(ledger, marker_of):
    """Certify, commit A, back up, commit B (lost by the restore). Returns (g1, a, b)."""
    g1 = ledger.certify(None)[0]
    boundary = int(ledger.call("select accepting_from from command_ledger_trust()")[0].timestamp() * 1000) + 1
    a, b = uuid7(boundary + 1), uuid7(boundary + 2)
    assert ledger.claim(a, g1, marker_of(g1)) == "claimed"
    ledger.backup()
    assert ledger.claim(b, g1, marker_of(g1)) == "claimed"
    return g1, a, b, boundary


# R7-1 at 6a7b0ce
old = Ledger(REVIEWED)
g1, a, b, _ = lost_history(old, lambda g: None)
old.restore_in_place()
state = {"trust": old.trust(), "lookup_b": old.lookup(b, g1), "close_b": old.close(b, g1)}
report("R7-1 6a7b0ce: in-place restore must not let close conclude non-execution for a request that executed",
       "MEETS" if state["close_b"] != "closed" else "FAILS", state)
old.dispose()

# R7-2 at 6a7b0ce
old = Ledger(REVIEWED)
old.certify(None)
boundary = int(old.call("select accepting_from from command_ledger_trust()")[0].timestamp() * 1000) + 1
state = {"claim_without_generation": old.claim(uuid7(boundary + 1), None)}
report("R7-2 6a7b0ce: a claim with no request generation must be refused",
       "MEETS" if state["claim_without_generation"] != "claimed" else "FAILS", state)
old.dispose()

# R7-1 revision 7, the procedure skipped (the stated limit)
new = Ledger(R7_HEAD)
g1, a, b, _ = lost_history(new, lambda g: g)
new.restore_in_place()
state = {"trust": new.trust(), "close_b": new.close(b, g1, g1)}
report("R7-1 revision 7, in-place restore WITHOUT the supported procedure (outside the guarantee)",
       "LIMIT" if state["close_b"] == "closed" else "MEETS", state)
new.dispose()

# R7-1 revision 7, the supported procedure
new = Ledger(R7_HEAD)
g1, a, b, _ = lost_history(new, lambda g: g)
steps = {}
inv = new.invalidate(g1)                                        # 1. invalidate: every deployment stops at once
steps["after_invalidate_stale_marker"] = new.claim(uuid7(int(time.time() * 1000) + 400_000), g1, g1)
marker = None                                                   # 2. every deployment's marker moved off g1
new.restore_in_place()                                          # 3. the in-place restore brings g1's certification back
steps["restored_trust"] = new.trust()
steps["close_b_maintenance_marker"] = new.close(b, g1, marker)
steps["claim_b_maintenance_marker"] = new.claim(b, g1, marker)
steps["certify_while_looking_trusted"] = new.certify(g1)        # refused: P4E13
new.invalidate(new.latest())                                    # 4. invalidate again after the restore
g3 = new.certify(new.latest())[0]                               # 5. new generation
marker = g3                                                     # 6. deployments set to g3
steps["stale_marker_g1_after_certify"] = new.close(b, g1, g1)
steps["close_b"] = new.close(b, g1, marker)
steps["claim_b"] = new.claim(b, g1, marker)
steps["lookup_b"] = new.lookup(b, g1, marker)
steps["replay_a"] = new.claim(a, g1, marker)
steps["report_b"] = new.call("select request_state from command_request_report_unverifiable(:a, :r, :c, 'load', 1, :g, :m)",
                             a=new.acct, r=b, c=CMD, g=g1, m=marker)
steps["reconcile_b"] = new.call("select request_state from command_request_reconcile(:o, :a, :r, :c, 'load', 1, 'executed',"
                                " 'provider SID found', :m)", o=new.operator, a=new.acct, r=b, c=CMD, m=marker)
steps["close_b_after"] = new.close(b, g1, marker)
ok = (inv and steps["after_invalidate_stale_marker"] == "P4E08" and steps["restored_trust"] == "trusted"
      and steps["close_b_maintenance_marker"] == "P4E08" and steps["claim_b_maintenance_marker"] == "P4E08"
      and steps["certify_while_looking_trusted"] == "P4E13" and steps["stale_marker_g1_after_certify"] == "P4E08"
      and steps["close_b"] == "P4E07" and steps["claim_b"] == "P4E07" and steps["lookup_b"] == "unverifiable"
      and steps["replay_a"] == "replay" and steps["report_b"] == ("reported",)
      and steps["reconcile_b"] == ("reconciled",) and steps["close_b_after"] == "reconciled")
report("R7-1 revision 7, in-place restore inside the supported procedure: no false non-execution conclusion",
       "MEETS" if ok else "FAILS", steps)
new.dispose()

# R7-2 revision 7
new = Ledger(R7_HEAD)
g1 = new.certify(None)[0]
boundary = int(new.call("select accepting_from from command_ledger_trust()")[0].timestamp() * 1000) + 1
fresh, kept = uuid7(boundary + 1), uuid7(boundary + 2)
new.claim(kept, g1, g1)
state = {"claim_missing": new.claim(fresh, None, g1), "close_missing": new.close(fresh, None, g1),
         "lookup_missing_no_row": new.lookup(fresh, None, g1), "lookup_missing_with_row": new.lookup(kept, None, g1),
         "claim_unknown": new.claim(fresh, uuid.uuid4(), g1), "claim_current": new.claim(fresh, g1, g1)}
ok = (state["claim_missing"] == "P4E12" and state["close_missing"] == "P4E12"
      and state["lookup_missing_no_row"] == "unverifiable" and state["lookup_missing_with_row"] == "committed"
      and state["claim_unknown"] == "P4E07" and state["claim_current"] == "claimed")
report("R7-2 revision 7: missing generation refused (P4E12), legacy lookup read-only, unknown refused, current executes",
       "MEETS" if ok else "FAILS", state)
new.dispose()

print("summary: " + ", ".join(f"{n.split(':')[0]}={v}" for n, v in results))
