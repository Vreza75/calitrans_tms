"""Reproduce LC-01B.3A-M01 R1 findings P2-01, P2-02, P2-03 on a disposable cluster.
Run under the disposable wrapper from the repository root (not a pytest module)."""
import os, secrets, subprocess, sys, threading, time
sys.path.insert(0, os.getcwd())
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

URL = os.environ["INBOX_CERTIFICATION_DATABASE_URL"]
A = make_url(URL).database
admin = create_engine(URL, isolation_level="AUTOCOMMIT")
head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
print("HEAD", head)

def mk(name):
    with admin.connect() as c:
        c.execute(text(f'create database "{name}"'))
    return make_url(URL).set(database=name).render_as_string(hide_password=False)

def drop(name):
    with admin.connect() as c:
        c.execute(text(f'drop database if exists "{name}" with (force)'))

# ---------------------------------------------------------------- P2-01
from tests.integration.operations_inbox import harness
B = f"{A}_b{secrets.token_hex(3)}"
urlB = mk(B)
with create_engine(urlB).begin() as c:
    c.execute(text("create table sentinel_b (v text)")); c.execute(text("insert into sentinel_b values ('B-original')"))
redirect = URL + f"?dbname={B}"
accepted = harness.require_scratch_database_url(redirect)
with create_engine(accepted).connect() as c:
    landed = c.execute(text("select current_database()")).scalar_one()
harness.reset_scratch_schema(accepted)          # what open_ledger() does next
with create_engine(urlB).connect() as c:
    migrated_b = c.execute(text("select to_regclass('command_requests') is not null")).scalar_one()
with create_engine(URL).connect() as c:
    migrated_a = c.execute(text("select to_regclass('command_requests') is not null")).scalar_one()
print(f"P2-01 guard accepted URL naming A with dbname=B: {accepted is not None}; connection landed in "
      f"{'B' if landed == B else landed}; M-01 installed in B={migrated_b}, in A={migrated_a}")
drop(B)

# ---------------------------------------------------------------- P2-03 (before P2-02 so the target is clean)
from tests.integration.operations_inbox.m01_support import FORWARD, ROLLBACK_RETAIN, script_body
C = f"{A}_c{secrets.token_hex(3)}"
urlC = mk(C)
harness.reset_scratch_schema(urlC)
eng = create_engine(urlC)
with eng.begin() as c:
    c.exec_driver_sql(script_body(ROLLBACK_RETAIN))
for holder_sql, label in (("select count(*) from command_requests", "reader"),
                          ("lock table command_requests in row exclusive mode", "writer")):
    holder = eng.connect(); htx = holder.begin(); holder.execute(text(holder_sql))
    out = {}
    def migrate():
        with eng.connect() as m:
            m.execute(text("set application_name = 'm01-repro-forward'")); m.commit()
            out["pid"] = m.execute(text("select pg_backend_pid()")).scalar_one(); m.commit()
            t0 = time.time()
            try:
                with m.begin():
                    m.exec_driver_sql(FORWARD)            # caller lock_timeout: default (0)
                out["result"] = "applied"
            except Exception as exc:
                out["result"] = type(exc).__name__ + ": " + str(getattr(exc, "orig", exc)).splitlines()[0]
            out["seconds"] = time.time() - t0
    t = threading.Thread(target=migrate); t.start()
    time.sleep(3.0)
    with eng.connect() as obs:
        locks = obs.execute(text(
            "select c.relname, l.mode, l.granted from pg_locks l join pg_class c on c.oid = l.relation "
            "where l.pid = :p and c.relname in ('app_users','command_requests','command_ledger_boundaries',"
            "'command_request_resolutions') order by 3 desc, 1"), {"p": out["pid"]}).all()
        state = obs.execute(text("select wait_event_type, wait_event from pg_stat_activity where pid = :p"),
                            {"p": out["pid"]}).one()
        # an app_users writer queues behind the held SHARE ROW EXCLUSIVE lock
        blocked = obs.execute(text("select count(*) from pg_locks l join pg_class c on c.oid = l.relation "
                                   "where c.relname = 'app_users' and l.granted and l.pid = :p"), {"p": out["pid"]}).scalar_one()
    print(f"P2-03 [{label}] after 3.0s the forward script is still running={t.is_alive()}, waiting on "
          f"{state[0]}/{state[1]}; its locks: {[tuple(r) for r in locks]}; holds app_users={bool(blocked)}")
    with eng.connect() as obs:
        obs.execute(text("select pg_cancel_backend(:p)"), {"p": out["pid"]}); obs.commit()
    t.join(10); htx.rollback(); holder.close()
    print(f"P2-03 [{label}] cancelled by the probe after {out['seconds']:.1f}s: {out['result']}")
eng.dispose(); drop(C)

# ---------------------------------------------------------------- P2-02
harness.reset_scratch_schema(URL)
e = create_engine(URL)
with e.begin() as c:
    s = c.execute(text("insert into app_users (email, display_name, password_hash, role, is_active) values "
                       "('sentinel@example.test','Sentinel','x','manager',true) returning id")).scalar_one()
from tests.integration.operations_inbox.m01_support import uuid7, H
with e.connect() as c:
    b = c.execute(text("select extract(epoch from max(recorded_at)) from command_ledger_boundaries")).scalar_one()
target = int(float(b) * 1000) + 300_001
while int(time.time() * 1000) + 299_000 < target:
    time.sleep(0.05)
rid = uuid7(target)
with e.begin() as c:
    row = c.execute(text("select * from command_request_claim(:a, :r, 'dispatch.log_communication', 1::smallint, :h, 'load', 1)"),
                    {"a": s, "r": rid, "h": H}).one()
    c.execute(text("update command_requests set result = '{\"sentinel\": true}'::jsonb, completed_at = clock_timestamp() where id = :i"), {"i": row[1]})
with e.begin() as c:
    c.execute(text("select * from command_ledger_record_boundary(:o, 'restore', 'sentinel boundary')"), {"o": s})
    c.execute(text("create schema m01_backup; create table m01_backup.sentinel (v text); insert into m01_backup.sentinel values ('keep')"))
    c.execute(text("create table m01_outbox (v text); insert into m01_outbox values ('keep')"))
def snapshot():
    with e.connect() as c:
        return {
            "sentinel_ledger_rows": c.execute(text("select count(*) from command_requests where to_regclass('command_requests') is not null and account_id = :s"), {"s": s}).scalar_one()
                if c.execute(text("select to_regclass('command_requests') is not null")).scalar_one() else "ledger dropped",
            "boundary_ids": [r[0] for r in c.execute(text("select id from command_ledger_boundaries order by id")).all()]
                if c.execute(text("select to_regclass('command_ledger_boundaries') is not null")).scalar_one() else "ledger dropped",
            "m01_backup.sentinel": c.execute(text("select to_regclass('m01_backup.sentinel') is not null")).scalar_one(),
            "m01_outbox": c.execute(text("select to_regclass('m01_outbox') is not null")).scalar_one(),
        }
print("P2-02 sentinels before the reviewed M-01 tests:", snapshot())
targets = ("tests/integration/operations_inbox/test_m01_ledger_recovery.py::test_supported_in_place_restore_never_concludes_non_execution_or_re_executes",
           "tests/integration/operations_inbox/test_m01_ledger_contracts.py::test_claim_and_outcome_commit_together_with_exact_bigint",
           "tests/integration/operations_inbox/test_m01_ledger_migration.py::test_the_destructive_rollback_removes_the_ledger_and_reapplication_blocks_old_ids",
           "tests/integration/operations_inbox/test_m01_ledger_contracts.py::test_a_timed_out_command_transaction_leaves_no_partial_changes")
for target in targets:
    try:
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", target],
                           capture_output=True, text=True, timeout=90)
        outcome = r.stdout.strip().splitlines()[-1]
    except subprocess.TimeoutExpired:
        outcome = "did not finish within 90s (killed by the probe)"
        with admin.connect() as c:
            c.execute(text("select pg_terminate_backend(pid) from pg_stat_activity where datname = :d and pid <> pg_backend_pid()"), {"d": A})
        e.dispose()
    print(f"  ran {target.split('::')[1]}: {outcome}")
    print("  sentinels now:", snapshot())
e.dispose()
