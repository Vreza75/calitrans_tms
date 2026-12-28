"""EI-1A customer-master concurrency (review rounds 5 and 6, F1).

Deterministic two-transaction probes on a disposable PostgreSQL database
with the customer-master lock of database/customer_master_lock_migration.sql:

  * Inbox decisions (confirm, update, link, create) hold the customer-master
    lock SHARED from right after their intake row lock to commit;
  * customer-identity writes (INSERT, rename, DELETE, TRUNCATE) need it
    EXCLUSIVE: a statement trigger only *tries* it (never waits, so it can
    close no wait cycle) and fails with SQLSTATE 55P03 while a decision
    holds it; cooperative writers (lock_customer_master_for_write) wait for
    it, bounded, before touching any row.

Each probe classifies the concurrent write as committed, busy (retryable
refusal), lock_timeout or deadlock. A deadlock is never an acceptable
outcome. Records come from genuine MIME ingestion (mime_ingest) or the
actual older ingestion code (legacy_ingest). Synthetic data only.
"""
import os
import threading
import time

import pytest
from sqlalchemy import create_engine, text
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

ZWSP_A, PLAIN_B, ZWSP2_C = "Harbor​Logistics", "HarborLogistics", "Harbor​​Logistics"
RENAME = "update customers set company_name = :n where id = :i"
RENAME_LOAD = "update loads set customer = :n where id = :i"
INSERT = "insert into customers (company_name) values (:n)"
DELETE = "delete from customers where id = :i"


@pytest.fixture(scope="module", autouse=True)
def _cleanup_worktrees():
    yield
    remove_worktrees()


@pytest.fixture
def second():
    """An independent connection pool for the concurrent customer writer."""
    engine = create_engine(require_scratch_database_url(), pool_pre_ping=True)
    yield engine
    engine.dispose()


def _classify(exc):
    code = getattr(getattr(exc, "orig", None), "pgcode", None)
    if code == "55P03":
        return "lock_timeout" if "lock timeout" in str(exc).lower() else "busy"
    if code == "40P01":
        return "deadlock"
    raise exc


def _write(engine, statements, *, cooperative=False, timeout_ms=1500):
    """Run one writer transaction. ``statements`` is [(sql, params)].
    Returns (outcome, seconds): committed, busy, lock_timeout or deadlock."""
    from repositories import customer_confirmation_repo

    started = time.monotonic()
    try:
        with engine.begin() as conn:
            conn.execute(text(f"set local lock_timeout = '{timeout_ms}ms'"))
            if cooperative:
                customer_confirmation_repo.lock_customer_master_for_write(conn, wait_seconds=timeout_ms / 1000)
            for statement, params in statements:
                conn.execute(text(statement), params)
        return "committed", time.monotonic() - started
    except customer_confirmation_repo.CustomerMasterBusy:
        return "busy", time.monotonic() - started
    except DBAPIError as exc:
        return _classify(exc), time.monotonic() - started


class Paused:
    """Run ``call`` in a thread, pausing it right after ``module.name``
    returns (first command-path call only) until released."""

    def __init__(self, monkeypatch, module, name, call):
        original = getattr(module, name)
        self.reached, self.release = threading.Event(), threading.Event()
        self.result = None

        def hooked(*args, **kwargs):
            value = original(*args, **kwargs)
            if kwargs.get("lock", True) and not self.reached.is_set():
                self.reached.set()
                assert self.release.wait(60), "test never released the paused command"
            return value

        monkeypatch.setattr(module, name, hooked)
        self.thread = threading.Thread(target=lambda: setattr(self, "result", call()), daemon=True)

    def __enter__(self):
        self.thread.start()
        assert self.reached.wait(30), "command never reached its hook"
        return self

    def __exit__(self, *exc):
        self.release.set()
        self.thread.join(60)
        assert not self.thread.is_alive()


def _legacy_confirmed(env):
    """A legacy (5e1c683) record whose label may be A, B or C, confirmed as
    B, with B's load."""
    env.customer(ZWSP_A)
    b_id = env.customer(PLAIN_B)
    env.customer(ZWSP2_C)
    booking = _booking()
    load_b = env.load(booking, PLAIN_B)
    intake = ingest_mime_at(ROUND_1_HEAD, env.engine, require_scratch_database_url(), _email(booking, ZWSP_A))
    assert env.post(intake, "confirm-customer", protected_confirmation(intake, PLAIN_B)).status_code == 200
    return intake, b_id, load_b


def _without(snapshot, columns, tables=("customers", "loads")):
    return {t: ([{k: v for k, v in row.items() if k not in columns} for row in rows] if t in tables else rows)
            for t, rows in snapshot.items()}


# --- Customer writes while a validated command holds its decision -------------

@pytest.mark.parametrize("route", ["update-load", "link-load"])
def test_customer_only_writes_during_a_validated_load_command(env, second, monkeypatch, route):
    """Customer-only UPDATE and DELETE (the round-5 deadlock) and INSERT,
    each attempted while the command holds its validation: refused at once
    (non-cooperative) or after a bounded wait (cooperative) - never a
    deadlock, never committed inside the window. The command commits."""
    from application.work_items import email_matching

    intake, b_id, load_b = _legacy_confirmed(env)
    payload = ({"load_id": load_b, "approved_fields": {"Warehouse": "Race Dock"}} if route == "update-load"
               else {"load_id": load_b})
    writes = {
        "rename": [(RENAME, {"n": "Bravo Freight", "i": b_id})],
        "delete": [(DELETE, {"i": b_id})],
        "phantom insert": [(INSERT, {"n": "Harbor​​​Logistics"})],
    }
    with Paused(monkeypatch, email_matching, "require_load_ownership",
                lambda: env.post(intake, route, payload)) as paused:
        for name, statements in writes.items():
            outcome, seconds = _write(second, statements)
            assert (outcome, seconds < 1.0) == ("busy", True), (name, outcome, seconds)
            outcome, _ = _write(second, statements, cooperative=True, timeout_ms=500)
            assert outcome == "busy", (name, outcome)
    assert paused.result.status_code == 200, paused.result.text
    if route == "update-load":
        assert _update(env, intake, load_b).status_code == 200          # exact retry
    # Afterwards the rename goes through and invalidates the confirmation.
    assert _write(second, writes["rename"])[0] == "committed"
    _refused(env, lambda: _update(env, intake, load_b), "customer_confirmation_stale")


def test_identity_writes_during_a_validated_confirmation(env, second, monkeypatch):
    """Renames into and out of the label's identity group, a phantom insert
    and a delete cannot commit between the confirmation's eligibility check
    and its commit."""
    from application.work_items import customer_confirmation

    a_id = env.customer(ZWSP_A)
    b_id = env.customer(PLAIN_B)
    g_id = env.customer("Globex Freight")
    booking = _booking()
    env.load(booking, PLAIN_B)
    intake = ingest_mime_at(ROUND_1_HEAD, env.engine, require_scratch_database_url(), _email(booking, ZWSP_A))

    with Paused(monkeypatch, customer_confirmation, "confirmation_ineligibility",
                lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, PLAIN_B))) as paused:
        for name, statements in {
            "rename out of the group": [(RENAME, {"n": "Bravo Freight", "i": b_id})],
            "rename into the group": [(RENAME, {"n": ZWSP2_C, "i": g_id})],
            "phantom insert": [(INSERT, {"n": ZWSP2_C})],
            "delete": [(DELETE, {"i": a_id})],
        }.items():
            outcome, seconds = _write(second, statements)
            assert (outcome, seconds < 1.0) == ("busy", True), (name, outcome, seconds)
    assert paused.result.status_code == 200, paused.result.text


def test_customer_rename_during_a_validated_create(env, second, monkeypatch):
    from application.work_items import email_matching

    a_id = env.customer(ZWSP_A)
    env.customer(PLAIN_B)
    booking = _booking()
    intake = ingest_mime(env.engine, f"New booking please.\nCustomer: {ZWSP_A}\nBooking Number: {booking}\n",
                         subject=f"New Booking {booking}")
    payload = {"approved_fields": {"Booking Number": booking, "Customer": ZWSP_A, "TYPE": "Import"}}
    with Paused(monkeypatch, email_matching, "require_supplied_customers_match",
                lambda: env.post(intake, "create-load", payload)) as paused:
        assert _write(second, [(RENAME, {"n": "Atlas Corp", "i": a_id})])[0] == "busy"
    assert paused.result.status_code == 200, paused.result.text


# --- Writers that also touch loads ------------------------------------------------

def test_loads_before_customers_writer_while_command_holds_the_lock(env, second, monkeypatch):
    """The command holds the customer-master lock but not yet the load row;
    the writer locks the load row, then its customer rename is refused at
    once (it never waits, so no cycle). The command then locks the load."""
    from repositories import customer_confirmation_repo

    intake, b_id, load_b = _legacy_confirmed(env)
    with Paused(monkeypatch, customer_confirmation_repo, "lock_customer_master_shared",
                lambda: _update(env, intake, load_b)) as paused:
        outcome, _ = _write(second, [(RENAME_LOAD, {"n": "Bravo Freight", "i": load_b}),
                                     (RENAME, {"n": "Bravo Freight", "i": b_id})])
        assert outcome == "busy"
    assert paused.result.status_code == 200, paused.result.text


def test_loads_before_customers_writer_holding_the_load_row(env, second):
    """The writer already holds the load row when the command starts: the
    command takes the customer-master lock, then waits for the load row;
    the writer's customer rename is refused at once, its transaction rolls
    back, and the command proceeds. No deadlock."""
    intake, b_id, load_b = _legacy_confirmed(env)
    result = {}
    with second.connect() as conn:
        transaction = conn.begin()
        conn.execute(text(RENAME_LOAD), {"n": "Bravo Freight", "i": load_b})      # holds the load row
        worker = threading.Thread(target=lambda: result.setdefault("r", _update(env, intake, load_b)), daemon=True)
        worker.start()
        time.sleep(1.0)
        assert worker.is_alive(), "the command did not wait for the load row"
        with pytest.raises(DBAPIError) as refused:
            conn.execute(text(RENAME), {"n": "Bravo Freight", "i": b_id})
        assert _classify(refused.value) == "busy"
        transaction.rollback()
    worker.join(60)
    assert result["r"].status_code == 200, result["r"].text


def test_customers_then_loads_writer_in_flight_invalidates_with_zero_writes(env, second):
    """A cooperative writer renames B and its load and is still in flight
    when the command arrives: the command waits for the customer-master
    lock, then decides on the committed rename: stale, zero writes."""
    from repositories import customer_confirmation_repo

    intake, b_id, load_b = _legacy_confirmed(env)
    before = env.snapshot()
    result = {}
    with second.connect() as conn:
        with conn.begin():
            customer_confirmation_repo.lock_customer_master_for_write(conn)
            conn.execute(text(RENAME), {"n": "Bravo Freight", "i": b_id})
            conn.execute(text(RENAME_LOAD), {"n": "Bravo Freight", "i": load_b})
            worker = threading.Thread(target=lambda: result.setdefault("r", _update(env, intake, load_b)),
                                      daemon=True)
            worker.start()
            time.sleep(1.0)
            assert worker.is_alive(), "the command did not wait for the in-flight customer write"
    worker.join(60)
    response = result["r"]
    assert response.status_code == 409 and "customer_confirmation_stale" in response.text, response.text
    # The other writer's rename (and its row revision bump, M-02) is excluded;
    # the command itself wrote nothing.
    assert _without(env.snapshot(), {"customer", "company_name", "updated_at", "row_revision"}) == \
           _without(before, {"customer", "company_name", "updated_at", "row_revision"})


def test_long_customer_write_makes_the_command_fail_retryably(env, second, monkeypatch):
    from repositories import customer_confirmation_repo

    intake, b_id, load_b = _legacy_confirmed(env)
    monkeypatch.setattr(customer_confirmation_repo, "CUSTOMER_MASTER_LOCK_WAIT_SECONDS", 0.5)
    before = env.snapshot()
    with second.connect() as conn:
        with conn.begin():
            customer_confirmation_repo.lock_customer_master_for_write(conn)
            response = _update(env, intake, load_b)              # waits 0.5 s, then gives up
            assert response.status_code == 409 and "customer_master_busy" in response.text, response.text
            assert env.snapshot() == before
    assert _update(env, intake, load_b).status_code == 200      # retry once the writer is done


def test_admin_customer_save_waits_for_the_inbox_command(env, monkeypatch):
    """The live customer writer (application.admin.commands.upsert_customer)
    waits for an in-flight Inbox decision instead of failing, then saves."""
    from application.admin.commands import upsert_customer
    from application.work_items import email_matching
    intake, _, load_b = _legacy_confirmed(env)
    env.user("admin")  # LC-01B.1: a signed admin session with a current account
    admin = env.actors["admin"]
    saved = {}
    with Paused(monkeypatch, email_matching, "require_load_ownership",
                lambda: _update(env, intake, load_b)) as paused:
        writer = threading.Thread(target=lambda: saved.setdefault(
            "r", upsert_customer(actor=admin, company_name="Harbor​​​Logistics") or "saved"))
        writer.start()
        time.sleep(0.5)
        assert writer.is_alive(), "the customer save did not wait for the Inbox decision"
    writer.join(30)
    assert paused.result.status_code == 200 and saved["r"] == "saved"
