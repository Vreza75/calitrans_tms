"""LC-01B.3 M-01 R6 probes (design evidence only; never run against production).

R6-1 reproduces the reviewed defect on the revision-5 reference model at
b52fb62 and runs the same steps on the revision-6 model in this directory:
a command commits (its SMS is sent), its response is lost, the ledger loses
the row (destructive rollback and re-creation, or restore to an earlier
backup), and the client recovers.

R6-2, when INBOX_CERTIFICATION_DATABASE_URL points at a disposable cluster,
checks that every fingerprint source the revision-6 SQL reads is readable by
an ordinary role without privileges (the application does not run as a
superuser).

Usage (from the repository root):
    python docs/architecture/evidence/lc01b3_design/probe_m01_r6.py
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REVIEWED = "b52fb62a05763658b0aecc7d019d85f868c437e7"
results: list[tuple[str, bool]] = []


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def report(name, meets, detail):
    results.append((name, meets))
    print(f"{'MEETS' if meets else 'FAILS'} {name}  [{detail}]")


def lost_history(m, *, how):
    server, storage = m.server_at(), m.Storage()
    reg = m.PendingRegister(storage, m.ACCOUNT)
    snapshot = server.backup() if hasattr(server, "backup") else None
    rid = m.submit(server, reg)
    server.command(m.ACCOUNT, rid, m.IDENT, m.fingerprint(m.PAYLOAD), "row-1 (SMS sent)")
    if hasattr(server, "restore"):                    # revision 6: the events the database actually goes through
        server.restore(snapshot) if how == "restore" else server.drop_ledger()
        server.certify(m.OPERATOR, server.trust()[1] if how == "restore" else None)
        server.now += m.SKEW + 1
    else:                                             # revision 5 has no notion of either: the row is just gone
        server.rows = {}
    state = m.recover(server, reg, rid, close_if_unknown=True)
    retry = server.command(m.ACCOUNT, rid, m.IDENT, m.fingerprint(m.PAYLOAD), "row-2 (SMS sent again)")
    return state, m.can_start_new_action(reg.get(rid)), retry.get("error"), len(server.executions)


with tempfile.TemporaryDirectory() as tmp:
    old_path = os.path.join(tmp, "model_b52fb62.py")
    with open(old_path, "w", encoding="utf-8") as fh:
        fh.write(subprocess.run(["git", "show", f"{REVIEWED}:docs/architecture/evidence/lc01b3_design/contract_scenarios.py"],
                                check=True, capture_output=True, text=True).stdout)
    old = load("model_b52fb62", old_path)
    # The revision-6 model as reviewed (6a7b0ce); the working tree carries later revisions.
    r6_path = os.path.join(tmp, "model_r6.py")
    with open(r6_path, "w", encoding="utf-8") as fh:
        fh.write(subprocess.run(["git", "show", "6a7b0cec38955fdc575606ee52f9780ee4f7b639:"
                                 "docs/architecture/evidence/lc01b3_design/contract_scenarios.py"],
                                check=True, capture_output=True, text=True).stdout)
    new = load("model_r6", r6_path)
    for how in ("drop_and_recreate", "restore"):
        state, new_action, retry, executions = lost_history(old, how=how)
        report(f"R6-1 b52fb62 model, {how}: recovery after lost history must not read absence as non-execution",
               state not in ("closed_not_executed",) and not new_action,
               f"recover={state}, new action allowed={new_action}, exact retry={retry}, executions={executions}")
        state, new_action, retry, executions = lost_history(new, how=how)
        report(f"R6-1 revision 6 model, {how}: recovery after lost history must not read absence as non-execution",
               state == "needs_reconciliation" and not new_action and executions == 1,
               f"recover={state}, new action allowed={new_action}, exact retry={retry}, executions={executions}")

url = os.environ.get("INBOX_CERTIFICATION_DATABASE_URL")
if url:
    from sqlalchemy import create_engine, text
    engine = create_engine(url)
    with engine.begin() as c:
        server = c.execute(text("show server_version")).scalar_one()
        c.execute(text("do $$ begin if not exists (select 1 from pg_roles where rolname = 'm01_probe_app') then"
                       " create role m01_probe_app nologin; end if; end $$"))
    sources = {
        "system identifier": "select system_identifier::text from pg_control_system()",
        "WAL timeline": "select substr(pg_walfile_name(pg_current_wal_lsn()), 1, 8)",
        "database OID": "select oid::text from pg_database where datname = current_database()",
        "server start time": "select pg_postmaster_start_time()::text",
        "relation OID": "select to_regclass('pg_class')::oid::text",
    }
    readable = {}
    for label, sql in sources.items():
        with engine.connect() as c:
            tx = c.begin()
            try:
                c.execute(text("set local role m01_probe_app"))
                readable[label] = c.execute(text(sql)).scalar() is not None
            except Exception as exc:  # noqa: BLE001
                readable[label] = f"refused: {str(exc).splitlines()[0][:80]}"
            tx.rollback()
    with engine.begin() as c:
        c.execute(text("drop role m01_probe_app"))
    report(f"R6-2 PostgreSQL {server}: every fingerprint source is readable by a role without privileges",
           all(v is True for v in readable.values()), ", ".join(f"{k}={v}" for k, v in readable.items()))
else:
    print("NOTE R6-2 not run: no disposable database URL")

print(f"{sum(1 for _, ok in results if ok)}/{len(results)} MEETS")
