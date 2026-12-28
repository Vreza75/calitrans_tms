"""EI-1A review round 7: customer-master guard enforcement integrity.

Inbox customer-authorized mutations require the database guard
(customers_master_write_guard, installed by customer_master_lock_migration.sql
and customer_master_guard_hardening_migration.sql) to be intact in their own
transaction, and hold a table lock that keeps it so until commit. TRUNCATE
of customers is denied to non-superuser roles before it can request a lock.

Disposable PostgreSQL, synthetic data, genuine MIME ingestion (mime_ingest)
and records written by the actual older ingestion code (legacy_ingest).
Every refusal is checked against complete business/audit/event snapshots.
"""
import os
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from tests.integration.operations_inbox.harness import require_scratch_database_url
from tests.integration.operations_inbox.legacy_ingest import ROUND_1_HEAD, ingest_mime_at, remove_worktrees
from tests.integration.operations_inbox.mime_ingest import ingest_mime
from tests.integration.operations_inbox.test_ei1a_customer_identity import _booking, env  # noqa: F401
from tests.integration.operations_inbox.test_ei1a_provenance_attachments_routing import _email, _refused, _update
from tests.integration.operations_inbox.harness import protected_confirmation

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

DATABASE = Path(__file__).resolve().parents[3] / "database"
ZWSP_A, PLAIN_B, ZWSP2_C = "Harbor​Logistics", "HarborLogistics", "Harbor​​Logistics"
GUARD = "customer_master_guard_unavailable"
NO_OP = ("create or replace function customer_master_write_guard() returns trigger "
         "language plpgsql as $$ begin return null; end $$")
DRIFTS = {
    "disabled": "alter table customers disable trigger customers_master_write_guard",
    "all triggers disabled": "alter table customers disable trigger all",
    "enabled for origin only": "alter table customers enable trigger customers_master_write_guard",
    "dropped": "drop trigger customers_master_write_guard on customers",
    "function replaced": NO_OP,
    "events narrowed": ("drop trigger customers_master_write_guard on customers; "
                        "create trigger customers_master_write_guard before insert on customers "
                        "for each statement execute function customer_master_write_guard(); "
                        "alter table customers enable always trigger customers_master_write_guard"),
}


@pytest.fixture(scope="module", autouse=True)
def _cleanup_worktrees():
    yield
    remove_worktrees()


@pytest.fixture
def admin():
    """A superuser connection pool; reinstalls the guard exactly as the
    migrations do after each test."""
    engine = create_engine(require_scratch_database_url(), pool_pre_ping=True)
    yield engine
    with engine.begin() as conn:
        for name in ("customer_master_lock_migration.sql", "customer_master_guard_hardening_migration.sql"):
            conn.exec_driver_sql((DATABASE / name).read_text(encoding="utf-8"))
    engine.dispose()


def _apply(engine, sql):
    with engine.begin() as conn:
        conn.exec_driver_sql(sql)


def _drift(engine):
    from repositories import customer_confirmation_repo

    with engine.connect() as conn:
        return customer_confirmation_repo.customer_master_guard_drift(conn)


def _legacy_confirmed(env):
    env.customer(ZWSP_A)
    b_id = env.customer(PLAIN_B)
    env.customer(ZWSP2_C)
    booking = _booking()
    load_b = env.load(booking, PLAIN_B)
    intake = ingest_mime_at(ROUND_1_HEAD, env.engine, require_scratch_database_url(), _email(booking, ZWSP_A))
    assert env.post(intake, "confirm-customer", protected_confirmation(intake, PLAIN_B)).status_code == 200
    return intake, b_id, load_b


# --- Drift: controlled rejection, zero writes ---------------------------------------

@pytest.mark.parametrize("drift", list(DRIFTS), ids=list(DRIFTS))
def test_guard_drift_refuses_every_customer_authorized_mutation(env, admin, drift):
    intake, _, load_b = _legacy_confirmed(env)
    booking = _booking()
    create_intake = ingest_mime(env.engine, f"New booking please.\nCustomer: {PLAIN_B}\nBooking Number: {booking}\n",
                                subject=f"New Booking {booking}")
    assert _drift(admin) is None
    _apply(admin, DRIFTS[drift])
    assert _drift(admin) is not None

    for call in (
        lambda: _update(env, intake, load_b),
        lambda: env.post(intake, "link-load", {"load_id": load_b}),
        lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, PLAIN_B)),
        lambda: env.post(create_intake, "create-load", {"approved_fields": {
            "Booking Number": booking, "Customer": PLAIN_B, "TYPE": "Import"}}),
    ):
        _refused(env, call, GUARD)

    for name in ("customer_master_lock_migration.sql", "customer_master_guard_hardening_migration.sql"):
        _apply(admin, (DATABASE / name).read_text(encoding="utf-8"))
    assert _drift(admin) is None
    assert _update(env, intake, load_b).status_code == 200
    assert _update(env, intake, load_b).status_code == 200            # exact retry


def test_disabled_guard_cannot_let_an_in_flight_rename_authorize(env, admin):
    """The independent finding: with the trigger disabled, a rename in
    flight used to slip past the shared lock and the update committed
    (200). Now the update is refused before it reads any customer."""
    intake, b_id, load_b = _legacy_confirmed(env)
    _apply(admin, DRIFTS["disabled"])
    before = env.snapshot()
    result = {}
    with admin.connect() as conn:
        with conn.begin():
            conn.execute(text("update customers set company_name = 'Bravo Freight' where id = :i"), {"i": b_id})
            conn.execute(text("update loads set customer = 'Bravo Freight' where id = :i"), {"i": load_b})
            worker = threading.Thread(target=lambda: result.setdefault("r", _update(env, intake, load_b)), daemon=True)
            worker.start()
            worker.join(10)
    worker.join(60)
    response = result["r"]
    assert response.status_code == 409 and GUARD in response.text, response.text
    after = env.snapshot()
    # Columns the in-flight rename itself changes (its row revision bump too,
    # M-02); the refused command wrote nothing.
    unchanged = {"customer", "company_name", "updated_at", "row_revision"}
    strip = lambda snap: {t: [{k: v for k, v in r.items() if k not in unchanged} for r in rows]  # noqa: E731
                          for t, rows in snap.items()}
    assert strip(after) == strip(before)


# --- The verified guard cannot disappear before commit ------------------------------

@pytest.mark.parametrize("ddl", ["disabled", "dropped", "all triggers disabled"])
def test_guard_cannot_be_disabled_or_dropped_while_a_command_holds_it(env, admin, monkeypatch, ddl):
    from application.work_items import email_matching

    intake, _, load_b = _legacy_confirmed(env)
    original = email_matching.require_load_ownership
    reached, release = threading.Event(), threading.Event()

    def paused(*args, **kwargs):
        value = original(*args, **kwargs)
        if kwargs.get("lock", True) and not reached.is_set():
            reached.set()
            release.wait(60)
        return value

    monkeypatch.setattr(email_matching, "require_load_ownership", paused)
    result = {}
    worker = threading.Thread(target=lambda: result.setdefault("r", _update(env, intake, load_b)), daemon=True)
    worker.start()
    assert reached.wait(30)
    with pytest.raises(DBAPIError) as waited:
        with admin.begin() as conn:
            conn.exec_driver_sql("set local lock_timeout = '800ms'")
            conn.exec_driver_sql(DRIFTS[ddl])
    assert "lock timeout" in str(waited.value).lower()
    release.set()
    worker.join(60)
    assert result["r"].status_code == 200, result["r"].text
    assert _drift(admin) is None


# --- TRUNCATE: denied before it can lock --------------------------------------------

@pytest.fixture
def app_role(admin):
    """A non-superuser role with the application's DML privileges."""
    name = f"ei1a_app_{uuid4().hex[:8]}"
    password = uuid4().hex
    with admin.begin() as conn:
        conn.exec_driver_sql(f"create role {name} login password '{password}'")
        conn.exec_driver_sql(f"grant usage on schema public to {name}")
        conn.exec_driver_sql(f"grant select, insert, update, delete, truncate on all tables in schema public to {name}")
        conn.exec_driver_sql(f"grant usage, select on all sequences in schema public to {name}")
    # Re-apply the hardening migration: it revokes TRUNCATE from every grantee.
    _apply(admin, (DATABASE / "customer_master_guard_hardening_migration.sql").read_text(encoding="utf-8"))
    url = make_url(require_scratch_database_url()).set(username=name, password=password)
    engine = create_engine(url, pool_pre_ping=True)
    yield engine
    engine.dispose()
    with admin.begin() as conn:
        conn.exec_driver_sql(f"drop owned by {name}")
        conn.exec_driver_sql(f"drop role {name}")


def test_application_role_cannot_truncate_customers_but_keeps_dml(env, app_role):
    with pytest.raises(DBAPIError) as denied:
        with app_role.begin() as conn:
            conn.exec_driver_sql("truncate customers cascade")
    assert denied.value.orig.pgcode == "42501"                          # insufficient_privilege
    with app_role.begin() as conn:
        new_id = conn.execute(text("insert into customers (company_name) values ('Atlas Corp') returning id")).scalar_one()
        conn.execute(text("update customers set company_name = 'Atlas Corporation' where id = :i"), {"i": new_id})
        conn.execute(text("delete from customers where id = :i"), {"i": new_id})


def test_loads_first_truncate_is_denied_without_waiting(env, app_role):
    """A loads-first TRUNCATE could deadlock with a command waiting for
    the load row. The privilege check precedes the lock request: denied at
    once, and the command proceeds."""
    intake, _, load_b = _legacy_confirmed(env)
    result = {}
    with app_role.connect() as conn:
        transaction = conn.begin()
        conn.execute(text("update loads set dispatcher_notes = coalesce(dispatcher_notes, '') where id = :i"),
                     {"i": load_b})
        worker = threading.Thread(target=lambda: result.setdefault("r", _update(env, intake, load_b)), daemon=True)
        worker.start()
        time.sleep(1.0)                                    # the command now waits for the load row
        started = time.monotonic()
        with pytest.raises(DBAPIError) as denied:
            conn.exec_driver_sql("truncate customers cascade")
        assert denied.value.orig.pgcode == "42501" and time.monotonic() - started < 0.5
        transaction.rollback()
    worker.join(60)
    assert result["r"].status_code == 200, result["r"].text
