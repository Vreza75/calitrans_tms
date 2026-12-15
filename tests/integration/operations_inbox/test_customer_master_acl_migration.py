"""EI-1A review round 8: customer_master_guard_hardening_migration.sql across
PostgreSQL ACL configurations (EI1A-MIGRATION-ACL).

Each test builds an ACL on the disposable database's customers table,
re-runs the migration exactly as the runner does (one transaction, the
file through the DB-API driver) and checks:
  * every TRUNCATE entry is gone, including delegated (WITH GRANT OPTION)
    chains, without CASCADE;
  * every other ACL entry on customers - and every other table's ACL - is
    unchanged;
  * effective privileges (role inheritance included): no non-superuser
    role can TRUNCATE customers, the application-like role keeps SELECT,
    INSERT, UPDATE and DELETE;
  * unsupported configurations fail the whole migration with a clear
    message and leave everything unchanged.
A populated-upgrade test runs the real migration runner, compares complete
business snapshots, rolls back from the migration's own notices and
reinstalls. Synthetic data only.
"""
import os
from pathlib import Path
from uuid import uuid4

import psycopg2
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from tests.integration.operations_inbox.harness import require_scratch_database_url
from tests.integration.operations_inbox.test_ei1a_customer_identity import _booking, env  # noqa: F401

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

MIGRATION = "customer_master_guard_hardening_migration.sql"
PASSWORD = uuid4().hex
SQL = (Path(__file__).resolve().parents[3] / "database" / MIGRATION).read_text(encoding="utf-8")
ACL = """
    select pg_get_userbyid(a.grantor) as grantor,
           case when a.grantee = 0 then 'PUBLIC' else pg_get_userbyid(a.grantee) end as grantee,
           a.privilege_type as privilege, a.is_grantable as grantable
    from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
    where c.oid = cast(:table as regclass)
    order by 1, 2, 3, 4
"""


@pytest.fixture
def db(env):  # noqa: F811 - env migrates and resets the disposable database
    engine = create_engine(require_scratch_database_url(), pool_pre_ping=True)
    created = []

    def role(*, member_of=None, login=False):
        name = f"acl_{uuid4().hex[:8]}"
        with engine.begin() as conn:
            conn.exec_driver_sql(f"create role {name}" + (f" login password '{PASSWORD}'" if login else ""))
            if member_of:
                conn.exec_driver_sql(f"grant {member_of} to {name}")
        created.append(name)
        return name

    engine.role = role
    engine.created = created          # renamed and replacement roles are dropped too
    yield engine
    _restore_ownership(engine)
    with engine.begin() as conn:
        existing = set(conn.execute(text("select rolname from pg_roles")).scalars())
        created[:] = [name for name in dict.fromkeys(created) if name in existing]
        for name in created:                                    # test teardown only: CASCADE is fine here
            conn.exec_driver_sql(f"revoke all on all tables in schema public from {name} cascade")
        for name in reversed(created):
            conn.exec_driver_sql(f"reassign owned by {name} to postgres")
            conn.exec_driver_sql(f"drop owned by {name}")
            conn.exec_driver_sql(f"drop role {name}")
        conn.exec_driver_sql(SQL)                               # leave the guard as installed
    engine.dispose()


def _acl(engine, table="customers"):
    with engine.connect() as conn:
        return [tuple(row) for row in conn.execute(text(ACL), {"table": table}).all()]


def _all_other_acls(engine):
    with engine.connect() as conn:
        return conn.execute(text("""
            select c.oid::regclass::text, c.relacl::text from pg_class c
            join pg_namespace n on n.oid = c.relnamespace
            where n.nspname = 'public' and c.relkind in ('r', 'v', 'S') and c.oid <> 'customers'::regclass
            order by 1
        """)).all()


def _apply(engine, *, login=None):
    """Apply the migration file like the runner: one transaction, the whole
    file through the DB-API driver, connected as ``login`` (a role name;
    the superuser by default). Returns the NOTICE lines; raises the
    driver's error (with nothing committed) on failure."""
    url = make_url(require_scratch_database_url())
    connection = psycopg2.connect(host=url.host, port=url.port, dbname=url.database,
                                  user=login or url.username, password=PASSWORD if login else url.password)
    try:
        with connection.cursor() as cursor:
            cursor.execute("set client_min_messages = notice")
            cursor.execute(SQL)
        connection.commit()
        return [notice.strip() for notice in connection.notices]
    finally:
        connection.rollback()
        connection.close()


def _as(engine, role, statement):
    with engine.begin() as conn:
        conn.exec_driver_sql(f"set local role {role}")
        conn.exec_driver_sql(statement)


def _migration_owner(db, owner):
    """A non-superuser migration role as deployments use it: it owns the
    objects the migration creates or replaces and may create in public."""
    with db.begin() as conn:
        conn.exec_driver_sql(f"alter table customers owner to {owner}")
        conn.exec_driver_sql(f"grant create on schema public to {owner}")
        for table in ("customer_acl_rollback_executions", "customer_acl_rollback_entries"):
            conn.exec_driver_sql(f"alter table {table} owner to {owner}")
        conn.exec_driver_sql(f"alter function customer_acl_rollback_append_only() owner to {owner}")


def _restore_ownership(db):
    with db.begin() as conn:
        conn.exec_driver_sql("alter table customers owner to postgres")
        for table in ("customer_acl_rollback_executions", "customer_acl_rollback_entries"):
            conn.exec_driver_sql(f"alter table {table} owner to postgres")
        conn.exec_driver_sql("alter function customer_acl_rollback_append_only() owner to postgres")


def _non_truncate(acl):
    return [entry for entry in acl if entry[2] != "TRUNCATE"]


def _truncaters(engine):
    with engine.connect() as conn:
        return conn.execute(text("""
            select rolname from pg_roles
            where not rolsuper and has_table_privilege(oid, 'customers'::regclass, 'TRUNCATE') order by 1
        """)).scalars().all()


def _can(engine, role, privilege):
    with engine.connect() as conn:
        return conn.execute(text("select has_table_privilege(:r, 'customers', :p)"),
                            {"r": role, "p": privilege}).scalar_one()


# --- Supported configurations ------------------------------------------------------

def test_direct_grants(db):
    app = db.role()
    with db.begin() as conn:
        conn.exec_driver_sql(f"grant select, insert, update, delete, truncate on customers to {app}")
        conn.exec_driver_sql("grant truncate on customers to public")
    before, others = _acl(db), _all_other_acls(db)
    _apply(db)
    assert not [entry for entry in _acl(db) if entry[2] == "TRUNCATE"]
    assert _acl(db) == _non_truncate(before) and _all_other_acls(db) == others
    assert _truncaters(db) == []
    assert all(_can(db, app, p) for p in ("SELECT", "INSERT", "UPDATE", "DELETE"))


def test_delegated_grant_chains(db):
    """The PostgreSQL 17 finding (2BP01): owner -> X (grant option) -> Y
    (grant option) -> Z, next to unrelated INSERT delegation that must
    survive with its grant option."""
    x, y, z = db.role(), db.role(), db.role()
    with db.begin() as conn:
        conn.exec_driver_sql(f"grant truncate, insert on customers to {x} with grant option")
    _as(db, x, f"grant truncate on customers to {y} with grant option")
    _as(db, x, f"grant insert on customers to {y} with grant option")
    _as(db, y, f"grant truncate, insert on customers to {z}")
    before, others = _acl(db), _all_other_acls(db)
    notices = _apply(db)
    # x, y and z (the reset database's owner entry has no TRUNCATE already)
    assert len([n for n in notices if "revoking TRUNCATE" in n]) == 3
    assert _acl(db) == _non_truncate(before) and _all_other_acls(db) == others
    assert (x, z, "INSERT", False) not in _acl(db) and (y, z, "INSERT", False) in _acl(db)
    assert _truncaters(db) == []


def test_inherited_privilege_is_removed_but_dml_stays(db):
    group = db.role()
    app = db.role(member_of=group)
    with db.begin() as conn:
        conn.exec_driver_sql(f"grant select, insert, update, delete, truncate on customers to {group}")
    assert _can(db, app, "TRUNCATE")
    _apply(db)
    assert not _can(db, app, "TRUNCATE") and _truncaters(db) == []
    assert all(_can(db, app, p) for p in ("SELECT", "INSERT", "UPDATE", "DELETE"))


def test_repeat_run_changes_nothing(db):
    x, y = db.role(), db.role()
    with db.begin() as conn:
        conn.exec_driver_sql(f"grant truncate on customers to {x} with grant option")
    _as(db, x, f"grant truncate on customers to {y}")
    _apply(db)
    after_first = _acl(db)
    assert not [n for n in _apply(db) if "revoking TRUNCATE" in n] and _acl(db) == after_first


def test_non_superuser_owner_installs_dependency_safely(db):
    """The migration role owns customers and may act as each grantor."""
    owner = db.role(login=True)
    x, y = db.role(), db.role()
    _migration_owner(db, owner)
    with db.begin() as conn:
        conn.exec_driver_sql(f"grant {x} to {owner}")                     # owner may act as x
    _as(db, owner, f"grant truncate on customers to {x} with grant option")
    _as(db, x, f"grant truncate on customers to {y}")
    notices = _apply(db, login=owner)
    assert len([n for n in notices if "revoking TRUNCATE" in n]) == 2     # y (as x), then x
    assert _truncaters(db) == []


# --- Unsupported configurations: clear failure, nothing changed --------------------

def test_grantor_the_migration_role_cannot_act_as_is_rejected(db):
    owner = db.role(login=True)
    x, y = db.role(), db.role()
    _migration_owner(db, owner)
    _as(db, owner, f"grant truncate on customers to {x} with grant option")
    _as(db, x, f"grant truncate on customers to {y}")                        # owner is not a member of x
    before = _acl(db)
    with db.connect() as conn:
        trigger_before = conn.execute(text("select tgenabled::text from pg_trigger "
                                           "where tgname = 'customers_master_write_guard'")).scalar_one()
    with pytest.raises(psycopg2.Error) as rejected:
        _apply(db, login=owner)
    assert rejected.value.pgcode == "42501"
    assert "unsupported ACL configuration" in str(rejected.value) and x in str(rejected.value)
    assert _acl(db) == before                                              # nothing changed
    with db.connect() as conn:
        assert conn.execute(text("select tgenabled::text from pg_trigger "
                                 "where tgname = 'customers_master_write_guard'")).scalar_one() == trigger_before


def test_circular_grants_are_rejected(db):
    x, y = db.role(), db.role()
    with db.begin() as conn:
        conn.exec_driver_sql(f"grant truncate on customers to {x} with grant option")
    _as(db, x, f"grant truncate on customers to {y} with grant option")
    try:
        _as(db, y, f"grant truncate on customers to {x} with grant option")
    except Exception:
        pytest.skip("this PostgreSQL version refuses circular grants")
    before = _acl(db)
    with pytest.raises(psycopg2.Error) as rejected:
        _apply(db)
    assert "circular TRUNCATE grants" in str(rejected.value)
    assert _acl(db) == before


# --- Populated upgrade, rollback, reinstallation -----------------------------------

def _evidence(engine, execution=None):
    with engine.connect() as conn:
        header = conn.execute(text(
            "select * from customer_acl_rollback_executions "
            + ("where execution_id = :e" if execution else "order by captured_at desc limit 1")),
            {"e": execution} if execution else {}).mappings().first()
        entries = conn.execute(text(
            "select grantor, grantee, grantor_oid::bigint as grantor_oid, grantee_oid::bigint as grantee_oid, "
            "privilege, is_grantable, revoked_by_migration from customer_acl_rollback_entries where execution_id = :e order by position"),
            {"e": header["execution_id"]}).mappings().all()
    return dict(header), [dict(e) for e in entries]


def _pre_migration_state(db, env):
    """Business data plus the ACL and trigger mode before the migration:
    the trigger fires for ORIGIN only; TRUNCATE is granted to the owner,
    directly to an application-like role and by delegation (x -> y)."""
    env.customer("Harbor Logistics")
    env.load(_booking(), "Harbor Logistics")
    app, x, y = db.role(), db.role(), db.role()
    with db.begin() as conn:
        conn.exec_driver_sql("alter table customers enable trigger customers_master_write_guard")
        conn.exec_driver_sql("grant truncate on customers to postgres")
        conn.exec_driver_sql(f"grant select, insert, update, delete, truncate on customers to {app}")
        conn.exec_driver_sql(f"grant truncate on customers to {x} with grant option")
        conn.execute(text("delete from schema_migrations where filename = :f"), {"f": MIGRATION})
    _as(db, x, f"grant truncate on customers to {y}")
    return app, x, y


def _trigger_mode(engine):
    with engine.connect() as conn:
        return conn.execute(text("select tgenabled::text from pg_trigger "
                                 "where tgname = 'customers_master_write_guard'")).scalar_one()


def test_runner_install_records_complete_evidence_in_the_same_transaction(env, db):
    from scripts.run_migrations import run as run_migrations

    _pre_migration_state(db, env)
    original_acl, business = _acl(db), env.snapshot()
    assert run_migrations(require_scratch_database_url()) == 0

    header, entries = _evidence(db)
    assert [(e["grantor"], e["grantee"], e["privilege"], e["is_grantable"]) for e in entries] == original_acl
    assert header["entry_count"] == len(original_acl) and header["guard_trigger_enabled"] == "O"
    assert {(e["grantee"]) for e in entries if e["revoked_by_migration"]} == \
           {grantee for _, grantee, privilege, _ in original_acl if privilege == "TRUNCATE"}
    with db.connect() as conn:
        # The schema_migrations row was written by the same transaction.
        assert conn.execute(text("""
            select xmin::text = (cast(cast(:x as text) as bigint) % 4294967296)::text
            from schema_migrations where filename = :f
        """), {"x": str(header["xact_id"]), "f": MIGRATION}).scalar_one()
    assert _truncaters(db) == [] and _trigger_mode(db) == "A"
    assert env.snapshot() == business


def test_failed_installation_leaves_no_evidence_and_no_change(db):
    owner = db.role(login=True)
    x, y = db.role(), db.role()
    _migration_owner(db, owner)
    _as(db, owner, f"grant truncate on customers to {x} with grant option")
    _as(db, x, f"grant truncate on customers to {y}")                        # owner cannot act as x
    with db.connect() as conn:
        executions = conn.execute(text("select count(*) from customer_acl_rollback_executions")).scalar_one()
    before = _acl(db)
    with pytest.raises(psycopg2.Error):
        _apply(db, login=owner)
    with db.connect() as conn:
        assert conn.execute(text("select count(*) from customer_acl_rollback_executions")).scalar_one() == executions
    assert _acl(db) == before


def test_evidence_is_append_only_and_owner_only(env, db):
    app = db.role(login=True)
    with db.begin() as conn:
        conn.exec_driver_sql(f"grant select, insert, update, delete on all tables in schema public to {app}")
    _apply(db)                                                              # re-asserts the evidence ACL
    for statement in ("update customer_acl_rollback_executions set captured_by = 'x'",
                      "delete from customer_acl_rollback_entries",
                      "truncate customer_acl_rollback_entries",
                      "truncate customer_acl_rollback_executions cascade"):
        with pytest.raises(DBAPIError) as refused:                          # even the superuser
            with db.begin() as conn:
                conn.exec_driver_sql(statement)
        assert "append-only" in str(refused.value)
    url = make_url(require_scratch_database_url()).set(username=app, password=PASSWORD)
    runtime = create_engine(url)
    try:
        for statement in ("insert into customer_acl_rollback_executions (migration, table_owner, entry_count) "
                          "values ('forged', 'x', 0)",
                          "update customer_acl_rollback_entries set grantee = 'x'"):
            with pytest.raises(DBAPIError) as denied:
                with runtime.begin() as conn:
                    conn.exec_driver_sql(statement)
            assert denied.value.orig.pgcode == "42501"
    finally:
        runtime.dispose()


def test_operator_restore_is_exact_and_reinstall_works(env, db, capsys):
    """The intended workflow: install with the runner; plan, then apply,
    scripts/restore_customer_acl.py; the ACL and trigger mode equal the
    pre-migration state exactly; reinstall with the runner."""
    from scripts.restore_customer_acl import restore
    from scripts.run_migrations import run as run_migrations

    url = require_scratch_database_url()
    _pre_migration_state(db, env)
    original_acl, business = _acl(db), env.snapshot()
    assert run_migrations(url) == 0
    header, _ = _evidence(db)

    assert restore(url) == 0                                               # plan only
    assert "the installed execution" in capsys.readouterr().out
    assert _truncaters(db) == [] and _trigger_mode(db) == "A"              # unchanged

    assert restore(url, apply=True) == 0
    assert _acl(db) == original_acl and _trigger_mode(db) == "O"          # exact restoration
    assert env.snapshot() == business
    with db.connect() as conn:
        assert conn.execute(text("select count(*) from schema_migrations where filename = :f"),
                            {"f": MIGRATION}).scalar_one() == 0
    assert _evidence(db, header["execution_id"])[0]["execution_id"] == header["execution_id"]   # evidence kept

    assert run_migrations(url) == 0                                       # reinstall
    second, _ = _evidence(db)
    assert second["execution_id"] != header["execution_id"]
    assert _truncaters(db) == [] and _trigger_mode(db) == "A"
    assert restore(url, apply=True) == 0                                   # and again, from the new evidence
    assert _acl(db) == original_acl
    assert run_migrations(url) == 0
    assert env.snapshot() == business


def test_restore_refuses_when_the_result_would_differ(env, db):
    """If the current ACL has drifted so the evidence cannot be matched
    exactly, restoration changes nothing."""
    from scripts.restore_customer_acl import restore
    from scripts.run_migrations import run as run_migrations

    url = require_scratch_database_url()
    app, _, _ = _pre_migration_state(db, env)
    assert run_migrations(url) == 0
    with db.begin() as conn:
        conn.exec_driver_sql(f"revoke insert on customers from {app}")        # drift after the migration
    drifted = _acl(db)
    assert restore(url, apply=True) == 1
    assert _acl(db) == drifted and _trigger_mode(db) == "A"


# --- ARCH-31-01: only the installed execution's evidence is accepted -------------

def test_restore_rejects_evidence_of_another_execution(env, db):
    """A manual re-run of the file records evidence that belongs to no
    installation: naming it is refused before any change; the installed
    execution still restores exactly."""
    from scripts.restore_customer_acl import restore
    from scripts.run_migrations import run as run_migrations

    url = require_scratch_database_url()
    _pre_migration_state(db, env)
    original_acl = _acl(db)
    assert run_migrations(url) == 0
    installed, _ = _evidence(db)
    _apply(db)                                                             # outside the runner
    stray, _ = _evidence(db)
    assert stray["execution_id"] != installed["execution_id"]
    after_install = _acl(db)

    assert restore(url, execution=str(stray["execution_id"]), apply=True) == 1
    assert _acl(db) == after_install and _trigger_mode(db) == "A"
    assert restore(url, execution=str(installed["execution_id"]), apply=True) == 0
    assert _acl(db) == original_acl


def test_restore_rejects_a_missing_or_altered_installation_record(env, db):
    from scripts.restore_customer_acl import LEGACY_EXIT, restore
    from scripts.run_migrations import run as run_migrations

    url = require_scratch_database_url()
    _pre_migration_state(db, env)
    assert run_migrations(url) == 0
    after_install = _acl(db)
    with db.begin() as conn:                                               # association altered
        conn.execute(text("update schema_migrations set applied_at = applied_at - interval '1 second' "
                          "where filename = :f"), {"f": MIGRATION})
    assert restore(url, apply=True) == LEGACY_EXIT
    assert _acl(db) == after_install
    with db.begin() as conn:                                               # installation record missing
        conn.execute(text("delete from schema_migrations where filename = :f"), {"f": MIGRATION})
    assert restore(url, apply=True) == 1
    assert _acl(db) == after_install and _trigger_mode(db) == "A"


# --- ARCH-31-02: legacy installations without evidence -----------------------------

LEGACY_REVISION = "7b97194507e54bcdb15c710163d8ec8c72a3d5d7"   # master before evidence capture


def _install_legacy(db):
    """Install the hardening migration exactly as master 7b97194 shipped it
    (no evidence capture), the way the runner applies a file: one
    transaction with its schema_migrations row."""
    import subprocess

    legacy_sql = subprocess.run(
        ["git", "show", f"{LEGACY_REVISION}:database/{MIGRATION}"],
        cwd=Path(__file__).resolve().parents[3], capture_output=True, text=True)
    if legacy_sql.returncode != 0:
        pytest.skip(f"revision {LEGACY_REVISION[:7]} is not available in this clone")
    assert "customer_acl_rollback" not in legacy_sql.stdout
    with db.begin() as conn:
        conn.exec_driver_sql(legacy_sql.stdout)
        conn.execute(text("insert into schema_migrations (filename) values (:f)"), {"f": MIGRATION})


@pytest.mark.parametrize("evidence_tables", ["absent", "present"])
def test_legacy_installation_is_detected_and_never_restored(env, db, evidence_tables, capsys):
    from scripts.restore_customer_acl import LEGACY_EXIT, restore, status

    url = require_scratch_database_url()
    _pre_migration_state(db, env)
    if evidence_tables == "absent":
        with db.begin() as conn:      # a database that never ran the evidence-capturing version
            conn.exec_driver_sql("drop table customer_acl_rollback_entries, customer_acl_rollback_executions")
    _install_legacy(db)
    installed_acl, business = _acl(db), env.snapshot()
    with db.connect() as conn:
        executions = (conn.execute(text("select count(*) from customer_acl_rollback_executions")).scalar_one()
                      if evidence_tables == "present" else None)

    assert status(url) == LEGACY_EXIT
    assert "legacy_without_evidence" in capsys.readouterr().out
    assert restore(url) == LEGACY_EXIT                                      # plan refused too
    assert restore(url, apply=True) == LEGACY_EXIT
    assert "No ACL history is synthesized" in capsys.readouterr().err
    assert _acl(db) == installed_acl and _trigger_mode(db) == "A" and env.snapshot() == business
    if evidence_tables == "present":                                       # nothing fabricated
        with db.connect() as conn:
            assert conn.execute(text("select count(*) from customer_acl_rollback_executions")).scalar_one() \
                == executions
    if evidence_tables == "absent":                                        # leave the schema as installed
        with db.begin() as conn:
            conn.execute(text("delete from schema_migrations where filename = :f"), {"f": MIGRATION})
        from scripts.run_migrations import run as run_migrations
        assert run_migrations(url) == 0


# --- Runtime: effective privileges of the application role -------------------------

def test_runtime_role_truncate_privilege_is_guard_drift(db):
    """The command-time guard check also refuses when the runtime role has
    regained TRUNCATE (directly or through a role it inherits)."""
    from repositories import customer_confirmation_repo

    group = db.role()
    app = db.role(member_of=group, login=True)
    with db.begin() as conn:
        conn.exec_driver_sql(f"grant select, insert, update, delete on customers to {group}")
    url = make_url(require_scratch_database_url()).set(username=app, password=PASSWORD)
    runtime = create_engine(url)
    try:
        with runtime.connect() as conn:
            assert customer_confirmation_repo.customer_master_guard_drift(conn) is None
        with db.begin() as conn:
            conn.exec_driver_sql(f"grant truncate on customers to {group}")          # inherited
        with runtime.connect() as conn:
            assert customer_confirmation_repo.customer_master_guard_drift(conn) == "runtime role can TRUNCATE customers"
        _apply(db)                                                                     # migration removes it again
        with runtime.connect() as conn:
            assert customer_confirmation_repo.customer_master_guard_drift(conn) is None
            assert conn.execute(text("select has_table_privilege('customers', 'INSERT')")).scalar_one()
    finally:
        runtime.dispose()


# --- ARCH-31-01 (final): the ACL cannot change between capture and commit --------

def _admin_connection():
    url = make_url(require_scratch_database_url())
    return psycopg2.connect(host=url.host, port=url.port, dbname=url.database,
                            user=url.username, password=url.password)


def _run_in_background(function):
    import threading

    outcome = {}

    def target():
        try:
            outcome["result"] = function()
        except Exception as error:  # noqa: BLE001 - inspected by the test
            outcome["error"] = error

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, outcome


def _wait_for_blocked_migration(monitor, timeout=30.0):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with monitor.cursor() as cursor:
            cursor.execute("""
                select count(*) from pg_stat_activity
                where datname = current_database() and pid <> pg_backend_pid()
                  and wait_event_type = 'Lock'
            """)
            if cursor.fetchone()[0]:
                return
        time.sleep(0.05)
    raise AssertionError("the migration never blocked")


def _entries(engine, execution):
    return {(e["grantor"], e["grantee"], e["privilege"], e["is_grantable"])
            for e in _evidence(engine, execution)[1]}


def test_concurrent_grant_swap_after_capture_waits_for_commit(db):
    """The migration is held after it captured the ACL (its ALTER TABLE
    waits on a table lock); a concurrent swap (TRUNCATE moved from x to y)
    then cannot commit before the migration does. The evidence is exactly
    the ACL the migration revoked from: y never holds TRUNCATE unrecorded."""
    x, y = db.role(), db.role()
    with db.begin() as conn:
        conn.exec_driver_sql(f"grant truncate on customers to {x}")
    original = set(_acl(db))
    with db.connect() as conn:
        executions_before = set(conn.execute(text(
            "select execution_id from customer_acl_rollback_executions")).scalars())

    holder, monitor, swapper = _admin_connection(), _admin_connection(), _admin_connection()
    monitor.autocommit = True
    try:
        with holder.cursor() as cursor:                    # pauses the migration at step 2
            cursor.execute("lock table customers in row exclusive mode")
        thread, outcome = _run_in_background(lambda: _apply(db))
        _wait_for_blocked_migration(monitor)
        with pytest.raises(psycopg2.Error) as blocked, swapper.cursor() as cursor:
            cursor.execute("set lock_timeout = '1s'")
            cursor.execute(f"revoke truncate on customers from {x}")
            cursor.execute(f"grant truncate on customers to {y}")
        assert blocked.value.pgcode == "55P03"             # waits for the migration's ACL row
        swapper.rollback()
        holder.rollback()
        thread.join(60)
        assert not thread.is_alive() and "error" not in outcome, outcome.get("error")
    finally:
        for connection in (holder, monitor, swapper):
            connection.close()

    with db.connect() as conn:
        (execution,) = set(conn.execute(text(
            "select execution_id from customer_acl_rollback_executions")).scalars()) - executions_before
    assert _entries(db, execution) == original              # exact tuples, not a count
    assert set(_acl(db)) == {e for e in original if e[2] != "TRUNCATE"}
    assert _truncaters(db) == []


def test_concurrent_grant_swap_in_flight_at_capture_never_yields_wrong_evidence(db):
    """A swap already in flight when the migration starts: the migration
    either fails with nothing changed and no evidence, or records exactly
    the committed ACL it revoked from. Never the pre-swap tuples."""
    x, y = db.role(), db.role()
    with db.begin() as conn:
        conn.exec_driver_sql(f"grant truncate on customers to {x}")
    with db.connect() as conn:
        executions_before = set(conn.execute(text(
            "select execution_id from customer_acl_rollback_executions")).scalars())

    swapper, monitor = _admin_connection(), _admin_connection()
    monitor.autocommit = True
    try:
        with swapper.cursor() as cursor:                   # uncommitted swap holds the ACL row
            cursor.execute(f"revoke truncate on customers from {x}")
            cursor.execute(f"grant truncate on customers to {y}")
        thread, outcome = _run_in_background(lambda: _apply(db))
        _wait_for_blocked_migration(monitor)
        swapper.commit()
        thread.join(60)
        assert not thread.is_alive()
    finally:
        swapper.close()
        monitor.close()
    swapped = set(_acl(db))

    with db.connect() as conn:
        new = set(conn.execute(text(
            "select execution_id from customer_acl_rollback_executions")).scalars()) - executions_before
    if "error" in outcome:                                  # refused atomically
        assert not new
        assert any(e[1] == y and e[2] == "TRUNCATE" for e in swapped)
        _apply(db)                                          # a retry records the committed ACL
        with db.connect() as conn:
            new = set(conn.execute(text(
                "select execution_id from customer_acl_rollback_executions")).scalars()) - executions_before
    (execution,) = new
    entries = _entries(db, execution)
    assert ("postgres", y, "TRUNCATE", False) in entries and not any(e[1] == x and e[2] == "TRUNCATE"
                                                                      for e in entries)
    assert _truncaters(db) == []


# --- ARCH-31-04: rollback restores only the original database principals ----------

def _oid_acl(engine):
    """The customers ACL by role identity (OIDs; 0 is PUBLIC)."""
    with engine.connect() as conn:
        return set(conn.execute(text("""
            select a.grantor::oid::bigint, a.grantee::oid::bigint, a.privilege_type, a.is_grantable
            from pg_class c, aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) as a
            where c.oid = 'customers'::regclass
        """)).all())


def _oid(engine, role):
    with engine.connect() as conn:
        return conn.execute(text("select oid::bigint from pg_roles where rolname = :r"), {"r": role}).scalar_one()


def _rename(db, role, new_name):
    with db.begin() as conn:
        conn.exec_driver_sql(f"alter role {role} rename to {new_name}")
    db.created.append(new_name)


def _replacement(db, name):
    """A different role that takes over a former role's name."""
    with db.begin() as conn:
        conn.exec_driver_sql(f"create role {name}")
    db.created.append(name)


def _installed_with_public(db, env):
    from scripts.run_migrations import run as run_migrations

    app, x, y = _pre_migration_state(db, env)
    with db.begin() as conn:
        conn.exec_driver_sql("grant truncate on customers to public")
        conn.execute(text("delete from schema_migrations where filename = :f"), {"f": MIGRATION})
    original_acl, original_oids = _acl(db), _oid_acl(db)
    assert run_migrations(require_scratch_database_url()) == 0
    return app, x, y, original_acl, original_oids


def _assert_refused_without_writes(db, url, capsys, reason):
    """Plan and apply both refuse; the database is unchanged."""
    from scripts.restore_customer_acl import restore

    acl, oids, mode = _acl(db), _oid_acl(db), _trigger_mode(db)
    with db.connect() as conn:
        installed = conn.execute(text("select count(*) from schema_migrations where filename = :f"),
                                 {"f": MIGRATION}).scalar_one()
    capsys.readouterr()
    assert restore(url) != 0                                               # plan refused
    assert restore(url, apply=True) != 0                                   # apply refused
    err = capsys.readouterr().err
    assert reason in err, err
    assert _acl(db) == acl and _oid_acl(db) == oids and _trigger_mode(db) == mode
    with db.connect() as conn:
        assert conn.execute(text("select count(*) from schema_migrations where filename = :f"),
                            {"f": MIGRATION}).scalar_one() == installed


def test_restore_refuses_a_renamed_grantee(env, db, capsys):
    _, _, y, _, _ = _installed_with_public(db, env)
    _rename(db, y, f"{y}_renamed")
    _assert_refused_without_writes(db, require_scratch_database_url(), capsys, "renamed")


def test_restore_never_grants_to_a_role_that_reuses_a_grantee_name(env, db, capsys):
    """The PostgreSQL 17 finding: the original grantee was renamed and its
    former name given to another role. Restoration must not grant TRUNCATE
    to the replacement."""
    _, _, y, _, _ = _installed_with_public(db, env)
    original = _oid(db, y)
    _rename(db, y, f"{y}_moved")
    _replacement(db, y)
    replacement = _oid(db, y)
    assert replacement != original
    _assert_refused_without_writes(db, require_scratch_database_url(), capsys, "renamed")
    assert not _can(db, y, "TRUNCATE")
    assert not [e for e in _oid_acl(db) if e[1] == replacement]


def test_restore_refuses_a_renamed_or_replaced_grantor(env, db, capsys):
    """x granted TRUNCATE to y. x renamed, its name given to another role:
    acting "as x" would act as the replacement."""
    _, x, _, _, _ = _installed_with_public(db, env)
    _rename(db, x, f"{x}_moved")
    _assert_refused_without_writes(db, require_scratch_database_url(), capsys, "renamed")
    _replacement(db, x)
    _assert_refused_without_writes(db, require_scratch_database_url(), capsys, "renamed")
    assert not _can(db, x, "TRUNCATE")


def test_restore_refuses_a_deleted_role(env, db, capsys):
    _, _, y, _, _ = _installed_with_public(db, env)
    with db.begin() as conn:
        conn.exec_driver_sql(f"drop role {y}")           # y holds nothing after the migration
    _assert_refused_without_writes(db, require_scratch_database_url(), capsys, "no longer exists")


def test_restore_refuses_a_replaced_table_owner(env, db, capsys):
    owner = db.role()
    _installed_with_public(db, env)
    with db.begin() as conn:
        conn.exec_driver_sql(f"alter table customers owner to {owner}")
    _assert_refused_without_writes(db, require_scratch_database_url(), capsys, "owner")


def test_unchanged_roles_restore_exactly_by_identity_including_public_and_chains(env, db, capsys):
    """Legitimate rollback: delegated chain owner -> x -> y, a direct grant,
    and PUBLIC come back to exactly the original principals (OIDs)."""
    from scripts.restore_customer_acl import restore
    from scripts.run_migrations import run as run_migrations

    url = require_scratch_database_url()
    _, x, y, original_acl, original_oids = _installed_with_public(db, env)
    assert any(e[1] == 0 and e[2] == "TRUNCATE" for e in original_oids)   # PUBLIC
    assert ("postgres", x, "TRUNCATE", True) in original_acl and (x, y, "TRUNCATE", False) in original_acl
    header, entries = _evidence(db)
    by_name = {(e["grantor"], e["grantee"]): e for e in entries if e["privilege"] == "TRUNCATE"}
    assert by_name[(x, y)]["grantor_oid"] == _oid(db, x) and by_name[(x, y)]["grantee_oid"] == _oid(db, y)
    assert by_name[("postgres", "PUBLIC")]["grantee_oid"] == 0
    assert header["table_owner_oid"] == _oid(db, "postgres")

    assert restore(url) == 0
    assert restore(url, apply=True) == 0
    assert _oid_acl(db) == original_oids and _acl(db) == original_acl
    assert run_migrations(url) == 0                                       # reinstall still works


def test_evidence_without_role_identity_is_refused(env, db, capsys):
    """Evidence recorded before role identity was captured (PR #31 up to
    7ebe9e0) cannot prove who the principals were: refused, no writes."""
    _installed_with_public(db, env)
    with db.begin() as conn:                     # simulate the pre-ARCH-31-04 evidence shape
        conn.exec_driver_sql("alter table customer_acl_rollback_entries "
                             "drop column grantor_oid, drop column grantee_oid")
    try:
        _assert_refused_without_writes(db, require_scratch_database_url(), capsys, "role identity")
    finally:
        with db.begin() as conn:
            conn.exec_driver_sql("drop table customer_acl_rollback_entries, customer_acl_rollback_executions")
            conn.execute(text("delete from schema_migrations where filename = :f"), {"f": MIGRATION})
        from scripts.run_migrations import run as run_migrations
        assert run_migrations(require_scratch_database_url()) == 0


PRE_IDENTITY_REVISION = "7ebe9e073bd5fbd3c169cfbc34f9f6c726ee2f83"   # PR #31 before ARCH-31-04


def test_pre_identity_installation_is_refused_and_upgrades_in_place(env, db, capsys):
    """An installation by the reviewed 7ebe9e0 file (evidence without role
    identity): restore refuses with no write; after a manual rollback the
    current file reinstalls on the same evidence tables (identity columns
    added, old rows kept) and that installation restores by identity."""
    import subprocess

    from scripts.restore_customer_acl import restore
    from scripts.run_migrations import run as run_migrations

    old_sql = subprocess.run(["git", "show", f"{PRE_IDENTITY_REVISION}:database/{MIGRATION}"],
                             cwd=Path(__file__).resolve().parents[3], capture_output=True, text=True)
    if old_sql.returncode != 0:
        pytest.skip(f"revision {PRE_IDENTITY_REVISION[:7]} is not available in this clone")
    url = require_scratch_database_url()
    app, x, y = _pre_migration_state(db, env)
    original_acl, original_oids = _acl(db), _oid_acl(db)
    with db.begin() as conn:                        # the evidence tables as 7ebe9e0 created them
        conn.exec_driver_sql("drop table customer_acl_rollback_entries, customer_acl_rollback_executions")
        conn.exec_driver_sql(old_sql.stdout)        # installs like the runner: same transaction as its row
        conn.execute(text("insert into schema_migrations (filename) values (:f)"), {"f": MIGRATION})
    _assert_refused_without_writes(db, url, capsys, "role identity")

    with db.begin() as conn:                        # operator's manual rollback (from the NOTICE output)
        conn.exec_driver_sql(f"grant truncate on customers to postgres, {app}")
        conn.exec_driver_sql(f"grant truncate on customers to {x} with grant option")
        conn.exec_driver_sql("alter table customers enable trigger customers_master_write_guard")
        conn.execute(text("delete from schema_migrations where filename = :f"), {"f": MIGRATION})
    _as(db, x, f"grant truncate on customers to {y}")
    assert _oid_acl(db) == original_oids
    assert run_migrations(url) == 0                 # current file on the old tables
    with db.connect() as conn:
        assert conn.execute(text("select count(*) from customer_acl_rollback_executions "
                                 "where table_oid is null")).scalar_one() == 1      # old row kept
    assert restore(url, apply=True) == 0
    assert _oid_acl(db) == original_oids and _acl(db) == original_acl
    assert run_migrations(url) == 0


# --- ARCH-31-04 test closure: remaining identity branches and the apply race -------

def _tampered_execution(db, column, value):
    """Superuser-only simulation of evidence that no longer matches this
    database: the append-only trigger is lifted for one UPDATE and restored.
    Returns a callable that puts the original value back the same way."""
    def update(sql_value):
        with db.begin() as conn:
            conn.exec_driver_sql("alter table customer_acl_rollback_executions disable trigger "
                                 "customer_acl_rollback_executions_append_only")
            conn.execute(text(f"update customer_acl_rollback_executions set {column} = :v "
                              "where execution_id = :e"), {"v": sql_value, "e": execution})
            conn.exec_driver_sql("alter table customer_acl_rollback_executions enable always trigger "
                                 "customer_acl_rollback_executions_append_only")

    header, _ = _evidence(db)
    execution, original = header["execution_id"], header[column]
    update(value)
    return lambda: update(original)


def test_restore_refuses_a_deleted_grantor(env, db, capsys):
    """x (grantor of y's TRUNCATE) is dropped after the migration."""
    _, x, _, _, _ = _installed_with_public(db, env)
    with db.begin() as conn:
        conn.exec_driver_sql(f"drop owned by {x}")
        conn.exec_driver_sql(f"drop role {x}")
    _assert_refused_without_writes(db, require_scratch_database_url(), capsys, "no longer exists")


def test_restore_refuses_evidence_from_another_database(env, db, capsys):
    """What pg_dump/pg_restore or a cluster change looks like to the tool:
    the recorded database OID is not this database's."""
    _installed_with_public(db, env)
    restore_value = _tampered_execution(db, "database_oid", 1)
    try:
        _assert_refused_without_writes(db, require_scratch_database_url(), capsys, "another database")
    finally:
        restore_value()


def test_restore_refuses_a_replaced_customers_table(env, db, capsys):
    _installed_with_public(db, env)
    restore_value = _tampered_execution(db, "table_oid", 1)
    try:
        _assert_refused_without_writes(db, require_scratch_database_url(), capsys, "not the recorded table")
    finally:
        restore_value()


def test_status_reports_an_identity_failure(env, db, capsys):
    from scripts.restore_customer_acl import main

    url = require_scratch_database_url()
    _, _, y, _, _ = _installed_with_public(db, env)
    capsys.readouterr()
    assert main(["--database-url", url, "--status"]) == 0
    _rename(db, y, f"{y}_renamed")
    capsys.readouterr()
    assert main(["--database-url", url, "--status"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("installed_with_evidence") and "identity check failed" in out and "renamed" in out


def test_renaming_a_role_without_truncate_also_blocks_restore(env, db, capsys):
    """Documented strictness: every principal in the evidence must keep its
    name, including one that only holds SELECT and is not restored to."""
    z = db.role()
    with db.begin() as conn:
        conn.exec_driver_sql(f"grant select on customers to {z}")
    _installed_with_public(db, env)
    _rename(db, z, f"{z}_renamed")
    _assert_refused_without_writes(db, require_scratch_database_url(), capsys, "renamed")


def _racing_restore(db, monkeypatch, y, *, recheck_identities):
    """Run restore --apply while y is renamed and its name taken by another
    role after validation and planning, before the grants run."""
    import scripts.restore_customer_acl as tool

    real_plan, real_validate, calls = tool.plan, tool.validate_identities, []

    def racing_plan(conn, header, entries):
        steps = real_plan(conn, header, entries)
        _rename(db, y, f"{y}_moved")
        _replacement(db, y)
        return steps

    def validate(conn, header, entries):
        calls.append(1)
        if recheck_identities or len(calls) == 1:
            real_validate(conn, header, entries)

    monkeypatch.setattr(tool, "plan", racing_plan)
    monkeypatch.setattr(tool, "validate_identities", validate)
    return tool.restore(require_scratch_database_url(), apply=True), calls


def _assert_race_rolled_back(db, y, oids):
    replacement = _oid(db, y)
    assert not [e for e in _oid_acl(db) if e[1] == replacement]
    assert _oid_acl(db) == oids and not _can(db, y, "TRUNCATE")
    with db.connect() as conn:
        assert conn.execute(text("select count(*) from schema_migrations where filename = :f"),
                            {"f": MIGRATION}).scalar_one() == 1


def test_rename_race_during_apply_is_rolled_back_by_the_identity_recheck(env, db, capsys, monkeypatch):
    _, _, y, _, _ = _installed_with_public(db, env)
    oids = _oid_acl(db)
    capsys.readouterr()
    code, calls = _racing_restore(db, monkeypatch, y, recheck_identities=True)
    assert code == 1 and len(calls) == 2
    assert "was renamed" in capsys.readouterr().err
    _assert_race_rolled_back(db, y, oids)


def test_rename_race_during_apply_is_rolled_back_by_oid_verification_alone(env, db, capsys, monkeypatch):
    """Defence in depth: with the pre-commit identity re-check disabled, the
    OID comparison of the restored ACL still catches the grant that reached
    the replacement role, and rolls everything back."""
    _, _, y, _, _ = _installed_with_public(db, env)
    oids = _oid_acl(db)
    capsys.readouterr()
    code, calls = _racing_restore(db, monkeypatch, y, recheck_identities=False)
    assert code == 1 and len(calls) == 2
    assert "Restored state differs from the evidence" in capsys.readouterr().err
    _assert_race_rolled_back(db, y, oids)
