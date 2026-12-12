"""EI-1A review round 5, F1: customer-master changes concurrent with
customer authority (TOCTOU).

Deterministic two-transaction tests on a disposable PostgreSQL database.
Each command is paused by a hook placed right after its customer authority
and target validation, before it writes and commits. A second connection
then renames, adds or deletes a customer-master record that the validation
depended on:

  - while a command holds its validation, the customer-master change must
    wait (it is attempted with a short lock_timeout and must time out); the
    command then commits what was valid, and the change goes through after;
  - a change already in flight (uncommitted) when the command validates
    makes the command wait for it, then decide on the committed state:
    an invalidated confirmation is rejected with zero writes.

Records are ingested through genuine MIME (mime_ingest) or written by the
actual older ingestion code (legacy_ingest). Synthetic data only.
"""
import os
import threading
import time

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from tests.integration.operations_inbox.harness import require_scratch_database_url
from tests.integration.operations_inbox.legacy_ingest import ROUND_1_HEAD, ingest_mime_at, remove_worktrees
from tests.integration.operations_inbox.mime_ingest import ingest_mime
from tests.integration.operations_inbox.test_ei1a_customer_identity import _booking, env  # noqa: F401
from tests.integration.operations_inbox.test_ei1a_provenance_attachments_routing import _email, _refused, _update

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

ZWSP_A, PLAIN_B = "Harbor​Logistics", "HarborLogistics"


@pytest.fixture(scope="module", autouse=True)
def _cleanup_worktrees():
    yield
    remove_worktrees()


@pytest.fixture
def second():
    """An independent connection for the concurrent customer-master change."""
    engine = create_engine(require_scratch_database_url(), pool_pre_ping=True)
    yield engine
    engine.dispose()


class Paused:
    """Run ``call`` in a thread, pausing it inside ``module.name`` (after
    the wrapped function returns) until released."""

    def __init__(self, monkeypatch, module, name, call):
        original = getattr(module, name)
        self.reached, self.release = threading.Event(), threading.Event()
        self.result = None

        def hooked(*args, **kwargs):
            value = original(*args, **kwargs)
            if kwargs.get("lock", True) and not self.reached.is_set():
                self.reached.set()
                assert self.release.wait(30), "test never released the paused command"
            return value

        monkeypatch.setattr(module, name, hooked)
        self.thread = threading.Thread(target=lambda: setattr(self, "result", call()), daemon=True)

    def __enter__(self):
        self.thread.start()
        assert self.reached.wait(30), "command never reached its validation hook"
        return self

    def __exit__(self, *exc):
        self.release.set()
        self.thread.join(60)
        assert not self.thread.is_alive()


def _attempt(engine, statement, params, *, timeout_ms=1500):
    """Run one customer-master change; True if it committed, False if it
    had to wait longer than ``timeout_ms`` for the paused command."""
    try:
        with engine.begin() as conn:
            conn.execute(text(f"set local lock_timeout = '{timeout_ms}ms'"))
            conn.execute(text(statement), params)
        return True
    except OperationalError as exc:
        assert "lock timeout" in str(exc).lower(), exc
        return False


RENAME = "update customers set company_name = :n where id = :i"
INSERT = "insert into customers (company_name) values (:n)"
DELETE = "delete from customers where id = :i"


def _post(env, intake, route, payload):
    return env.post(intake, route, payload)


# --- Paused command: the customer-master change must wait -----------------------

@pytest.mark.parametrize("route", ["update-load", "link-load"])
def test_rename_of_the_label_customer_waits_for_a_validated_load_command(env, second, monkeypatch, route):
    """A current raw label names A. Renaming A while the command holds its
    validation would make the label name B instead; the rename waits."""
    from application.work_items import email_matching

    a_id = env.customer(ZWSP_A)
    env.customer(PLAIN_B)
    booking = _booking()
    load_a = env.load(booking, ZWSP_A)
    intake = ingest_mime(env.engine, _email(booking, ZWSP_A))
    payload = ({"load_id": load_a, "approved_fields": {"Warehouse": "Race Dock"}} if route == "update-load"
               else {"load_id": load_a})

    with Paused(monkeypatch, email_matching, "require_load_ownership",
                lambda: _post(env, intake, route, payload)) as paused:
        renamed = _attempt(second, RENAME, {"n": "Atlas Corp", "i": a_id})
    assert not renamed, "customer-master rename committed inside the command's validation window"
    assert paused.result.status_code == 200, paused.result.text
    assert _attempt(second, RENAME, {"n": "Atlas Corp", "i": a_id})   # goes through afterwards


def test_rename_of_the_confirmed_customer_waits_for_the_confirmation(env, second, monkeypatch):
    """A legacy label may be confirmed only as a record it could denote.
    Renaming the chosen record away while the confirmation is validated
    must wait, so no confirmation of a now-ineligible customer commits."""
    from application.work_items import customer_confirmation

    env.customer(ZWSP_A)
    b_id = env.customer(PLAIN_B)
    booking = _booking()
    env.load(booking, PLAIN_B)
    intake = ingest_mime_at(ROUND_1_HEAD, env.engine, require_scratch_database_url(), _email(booking, ZWSP_A))

    with Paused(monkeypatch, customer_confirmation, "confirmation_ineligibility",
                lambda: _post(env, intake, "confirm-customer", {"customer": PLAIN_B})) as paused:
        renamed = _attempt(second, RENAME, {"n": "Bravo Freight", "i": b_id})
    assert not renamed, "customer-master rename committed inside the confirmation's validation window"
    assert paused.result.status_code == 200, paused.result.text


def test_addition_and_deletion_wait_for_a_validated_confirmation(env, second, monkeypatch):
    from application.work_items import customer_confirmation

    a_id = env.customer(ZWSP_A)
    env.customer(PLAIN_B)
    booking = _booking()
    env.load(booking, PLAIN_B)
    intake = ingest_mime_at(ROUND_1_HEAD, env.engine, require_scratch_database_url(), _email(booking, ZWSP_A))

    with Paused(monkeypatch, customer_confirmation, "confirmation_ineligibility",
                lambda: _post(env, intake, "confirm-customer", {"customer": PLAIN_B})) as paused:
        added = _attempt(second, INSERT, {"n": "Harbor​​Logistics"})
        deleted = _attempt(second, DELETE, {"i": a_id})
    assert not added and not deleted
    assert paused.result.status_code == 200, paused.result.text


def test_rename_of_the_confirmed_customer_waits_for_the_load_command(env, second, monkeypatch):
    from application.work_items import email_matching

    env.customer(ZWSP_A)
    b_id = env.customer(PLAIN_B)
    env.customer("Harbor​​Logistics")
    booking = _booking()
    load_b = env.load(booking, PLAIN_B)
    intake = ingest_mime_at(ROUND_1_HEAD, env.engine, require_scratch_database_url(), _email(booking, ZWSP_A))
    assert env.post(intake, "confirm-customer", {"customer": PLAIN_B}).status_code == 200

    with Paused(monkeypatch, email_matching, "require_load_ownership",
                lambda: _update(env, intake, load_b)) as paused:
        renamed = _attempt(second, RENAME, {"n": "Bravo Freight", "i": b_id})
    assert not renamed
    assert paused.result.status_code == 200, paused.result.text
    # Once the rename commits, the confirmation no longer authorizes.
    assert _attempt(second, RENAME, {"n": "Bravo Freight", "i": b_id})
    _refused(env, lambda: _update(env, intake, load_b), "customer_confirmation_stale")
    assert _attempt(second, RENAME, {"n": PLAIN_B, "i": b_id})
    assert _update(env, intake, load_b).status_code == 200            # valid exact retry


def test_rename_of_the_label_customer_waits_for_create(env, second, monkeypatch):
    from application.work_items import email_matching

    a_id = env.customer(ZWSP_A)
    env.customer(PLAIN_B)
    booking = _booking()
    intake = ingest_mime(env.engine, f"New booking please.\nCustomer: {ZWSP_A}\nBooking Number: {booking}\n",
                         subject=f"New Booking {booking}")
    payload = {"approved_fields": {"Booking Number": booking, "Customer": ZWSP_A, "TYPE": "Import"}}

    with Paused(monkeypatch, email_matching, "require_supplied_customers_match",
                lambda: _post(env, intake, "create-load", payload)) as paused:
        renamed = _attempt(second, RENAME, {"n": "Atlas Corp", "i": a_id})
    assert not renamed
    assert paused.result.status_code == 200, paused.result.text


# --- In-flight change: the command waits, then decides on committed state ----

def _waiting_on_a_lock(engine, timeout=10.0):
    """Whether some backend is waiting on a heavyweight lock (the command
    waiting for the in-flight customer-master change)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with engine.connect() as conn:
            if conn.execute(text("select exists (select 1 from pg_stat_activity "
                                 "where wait_event_type = 'Lock' and pid <> pg_backend_pid())")).scalar_one():
                return True
        time.sleep(0.05)
    return False


def test_in_flight_rename_invalidates_the_confirmation_with_zero_writes(env, second):
    env.customer(ZWSP_A)
    b_id = env.customer(PLAIN_B)
    env.customer("Harbor​​Logistics")
    booking = _booking()
    load_b = env.load(booking, PLAIN_B)
    intake = ingest_mime_at(ROUND_1_HEAD, env.engine, require_scratch_database_url(), _email(booking, ZWSP_A))
    assert env.post(intake, "confirm-customer", {"customer": PLAIN_B}).status_code == 200

    before = env.snapshot()
    result = {}
    with second.connect() as conn:
        rename = conn.begin()
        # A customer rename with its loads (uncommitted): B no longer
        # matches the legacy label, but still owns load_b by ID.
        conn.execute(text(RENAME), {"n": "Bravo Freight", "i": b_id})
        conn.execute(text("update loads set customer = :n where id = :i"), {"n": "Bravo Freight", "i": load_b})
        worker = threading.Thread(target=lambda: result.setdefault("r", _update(env, intake, load_b)), daemon=True)
        worker.start()
        assert _waiting_on_a_lock(env.engine), "the command did not wait for the in-flight rename"
        rename.commit()
    worker.join(60)
    response = result["r"]
    assert response.status_code == 409 and "customer_confirmation_stale" in response.text, response.text
    after = env.snapshot()
    # Zero writes by the command: everything but the rename itself (the
    # customer's name, and its load's customer name and updated_at) is
    # unchanged.
    renamed = {"customers", "loads"}
    assert {t: rows for t, rows in after.items() if t not in renamed} == \
           {t: rows for t, rows in before.items() if t not in renamed}

    def without_rename(rows, *columns):
        return [{k: v for k, v in row.items() if k not in columns} for row in rows]

    assert without_rename(after["loads"], "customer", "updated_at") == \
           without_rename(before["loads"], "customer", "updated_at")
    assert without_rename(after["customers"], "company_name", "updated_at") == \
           without_rename(before["customers"], "company_name", "updated_at")
    assert [r for r in after["customers"] if r["id"] == b_id][0]["company_name"] == "Bravo Freight"
