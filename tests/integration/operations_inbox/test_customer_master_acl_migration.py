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
    yield engine
    with engine.begin() as conn:
        conn.exec_driver_sql("alter table customers owner to postgres")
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
    assert _apply(db) == [] and _acl(db) == after_first


def test_non_superuser_owner_installs_dependency_safely(db):
    """The migration role owns customers and may act as each grantor."""
    owner = db.role(login=True)
    x, y = db.role(), db.role()
    with db.begin() as conn:
        conn.exec_driver_sql(f"alter table customers owner to {owner}")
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
    with db.begin() as conn:
        conn.exec_driver_sql(f"alter table customers owner to {owner}")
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

def test_populated_upgrade_rollback_and_reinstall(env, db):
    """A database with business data and pre-migration ACLs. The migration
    installs (its notices recorded), business data is untouched, the
    notices roll the ACL back exactly, and the real runner reinstalls it."""
    from scripts.run_migrations import run as run_migrations

    env.customer("Harbor Logistics")
    env.load(_booking(), "Harbor Logistics")
    app, x, y = db.role(), db.role(), db.role()
    with db.begin() as conn:
        # The pre-migration state: trigger fires for ORIGIN only; TRUNCATE
        # granted to the owner, directly and by delegation.
        conn.exec_driver_sql("alter table customers enable trigger customers_master_write_guard")
        conn.exec_driver_sql("grant truncate on customers to postgres")
        conn.exec_driver_sql(f"grant select, insert, update, delete, truncate on customers to {app}")
        conn.exec_driver_sql(f"grant truncate on customers to {x} with grant option")
        conn.execute(text("delete from schema_migrations where filename = :f"), {"f": MIGRATION})
    _as(db, x, f"grant truncate on customers to {y}")
    original_acl, business = _acl(db), env.snapshot()

    notices = _apply(db)
    assert _truncaters(db) == [] and _acl(db) == _non_truncate(original_acl)
    assert env.snapshot() == business                                      # zero business-data changes

    # Rollback: the trigger mode, then the notices' grants, parents first.
    rollback = [n.split("Rollback, as that grantor: ", 1)[1] for n in notices if "Rollback, as" in n]
    assert len(rollback) == 4
    with db.begin() as conn:
        conn.exec_driver_sql("alter table customers enable trigger customers_master_write_guard")
        for statement in reversed(rollback):
            conn.exec_driver_sql(statement)
    assert sorted(_acl(db)) == sorted(original_acl)                        # exact rollback
    assert env.snapshot() == business

    # Reinstall through the real runner (one transaction per file).
    url = require_scratch_database_url()
    assert run_migrations(url) == 0
    assert _truncaters(db) == [] and _acl(db) == _non_truncate(original_acl)
    with db.connect() as conn:
        assert conn.execute(text("select tgenabled::text from pg_trigger "
                                 "where tgname = 'customers_master_write_guard'")).scalar_one() == "A"
    assert run_migrations(url) == 0                                        # already applied: skipped
    assert env.snapshot() == business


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
