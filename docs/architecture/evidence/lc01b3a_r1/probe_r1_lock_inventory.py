"""Inventory the relation locks the M-01 forward script holds at its end: fresh install and retained-ledger
reapplication. Run under the disposable wrapper from the repository root to inventory."""
import os, sys
sys.path.insert(0, os.getcwd())
from sqlalchemy import create_engine, text
from tests.integration.operations_inbox import harness
from tests.integration.operations_inbox.m01_support import FORWARD, ROLLBACK_DROP, ROLLBACK_RETAIN, script_body
import subprocess
print("HEAD", subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip())
url = os.environ["INBOX_CERTIFICATION_DATABASE_URL"]
harness.reset_scratch_schema(url)
e = create_engine(url)
LOCKS = ("select c.relname, c.relkind, l.mode from pg_locks l join pg_class c on c.oid = l.relation "
         "join pg_namespace n on n.oid = c.relnamespace where l.pid = pg_backend_pid() and l.locktype = 'relation' "
         "and n.nspname = 'public' order by 1, 3")
for case, prep in (("fresh install", ROLLBACK_DROP), ("retained-ledger reapplication", ROLLBACK_RETAIN)):
    with e.begin() as c:
        c.exec_driver_sql(script_body(prep))
    with e.connect() as c:
        tx = c.begin()
        existing = {r[0] for r in c.execute(text("select relname from pg_class where relnamespace = 'public'::regnamespace"))}
        c.exec_driver_sql(FORWARD)
        rows = c.execute(text(LOCKS)).all()
        tx.commit()
    print(f"{case}: relation locks held at the end of the forward script (public schema)")
    for name, kind, mode in rows:
        print(f"  {name:45s} relkind={kind}  {mode:24s} {'pre-existing' if name in existing else 'created by the script'}")
