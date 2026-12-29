"""Exact P1-01 / P1-02 reproductions on a disposable PostgreSQL database.

Self-contained so the same file runs unchanged against untouched master
(where it must fail, demonstrating each defect) and against the EI-1A
integration (where every blocked request must leave persisted state
untouched).

P1-01: conflicting booking labels EI-5201 and EI-5202 collapsed into one
identifier, allowing an incorrect warehouse update.
P1-02: the customer-scoped load lookup was unavailable, but a direct
authenticated create-load request inserted a load, and the Streamlit
create path permitted creation.
"""
import json
import os
import secrets
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from tests.version_support import current_load_revision, current_work_item_revision
from api.main import app
from application.auth.password import hash_password
from db_client import get_engine
from repositories.user_repo import create_user
from tests.integration.operations_inbox.harness import (
    require_scratch_database_url,
    reset_scratch_schema,
    scratch_database,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

CUSTOMER = "Synthetic EI Shipper"
_TABLES = ("loads", "status_events", "order_intake", "documents", "load_communications", "domain_events")


@pytest.fixture
def env(monkeypatch):
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    monkeypatch.setenv("SESSION_SECRET_KEY", secrets.token_hex(32))
    monkeypatch.setenv("API_AUTH_DEV_MODE", "false")
    with scratch_database(url):
        engine = get_engine(url)
        email = f"dispatcher-{uuid4().hex[:10]}@example.invalid"
        password = secrets.token_hex(20)
        create_user(email=email, display_name="P1 Dispatcher", password_hash=hash_password(password), role="dispatcher")
        client = TestClient(app)
        login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200
        yield engine, client, {"Authorization": "Bearer " + login.json()["token"]}


def _snapshot(engine):
    with engine.connect() as conn:
        return {
            table: conn.execute(text(f"select to_jsonb(t) from {table} t order by t.id")).scalars().all()
            for table in _TABLES
        }


def _email_intake(engine, subject, body, parsed):
    with engine.begin() as conn:
        return conn.execute(text("""
            insert into order_intake (source, source_subject, raw_text, parsed_data, intake_status, request_type)
            values ('operations_email', :subject, :body, cast(:parsed as jsonb), 'Synced', 'Booking Update')
            returning id
        """), {"subject": subject, "body": body, "parsed": json.dumps(parsed)}).scalar_one()


def _existing_load(engine, booking, warehouse):
    with engine.begin() as conn:
        return conn.execute(text("""
            insert into loads (booking_number, customer, warehouse, status)
            values (:b, :c, :w, 'New') returning id
        """), {"b": booking, "c": CUSTOMER, "w": warehouse}).scalar_one()


def _customer_lookup_outage(engine):
    """Fail only the customer-scoped booking lookup (old LIKE matcher or the
    new exact resolver), never source-intake or insert statements."""
    def fail(_conn, _cursor, statement, *_args):
        lowered = statement.lower()
        if (lowered.lstrip().startswith("select") and "from loads where" in lowered
                and "booking_number" in lowered and "source_intake_id" not in lowered):
            raise RuntimeError("synthetic customer-scoped lookup outage")
    return fail


def test_p1_01_conflicting_booking_labels_cannot_update_warehouse(env):
    engine, client, headers = env
    from services.email_parser import parse_email_text
    from services.operations_inbox_service import build_operations_email_classification

    load_id = _existing_load(engine, "EI-5201", None)  # blank: non-overwrite update would fill it
    subject = "Warehouse change"
    body = (
        "Please update the delivery warehouse.\n"
        "Booking Number: EI-5201\n"
        "Booking Number: EI-5202\n"
        f"Customer: {CUSTOMER}\n"
        "Warehouse: Wrong Dock\n"
    )
    parsed = parse_email_text(subject, body)
    parsed["Customer"] = CUSTOMER
    candidates = {c.get("value") for c in parsed.get("_field_candidates") or []
                  if c.get("field") == "Booking Number" and c.get("valid")}
    assert {"EI-5201", "EI-5202"} <= candidates, "parser must preserve both booking labels"

    intake = _email_intake(engine, subject, body, parsed)
    before = _snapshot(engine)
    # Direct authenticated API bypass: target the load the old matcher picked.
    response = client.post(
        f"/api/v1/work-items/{intake}/update-load",
        json={"load_id": load_id, "approved_fields": {"Warehouse": "Wrong Dock"},
              "expected_row_revision": current_work_item_revision(engine, intake),
              "expected_load_row_revision": current_load_revision(engine, load_id)},
        headers=headers,
    )
    assert response.status_code == 409, response.text
    assert _snapshot(engine) == before
    with engine.connect() as conn:
        assert conn.execute(text("select warehouse from loads where id=:i"), {"i": load_id}).scalar_one() is None

    classification = build_operations_email_classification(subject, body, parsed)
    assert classification.get("matched_load_id") is None, (
        f"conflicting labels collapsed to load {classification.get('matched_load_id')}"
    )


def _new_booking_intake(engine):
    booking = f"EI-{uuid4().hex[:6].upper()}"
    parsed = {"Customer": CUSTOMER, "Booking Number": booking, "TYPE": "Import"}
    body = f"New booking\nBooking Number: {booking}\nCustomer: {CUSTOMER}\n"
    return _email_intake(engine, "New Booking", body, parsed), parsed


def test_p1_02_customer_lookup_outage_blocks_direct_api_create(env):
    engine, client, headers = env
    intake, parsed = _new_booking_intake(engine)
    before = _snapshot(engine)
    fail = _customer_lookup_outage(engine)
    event.listen(engine, "before_cursor_execute", fail)
    try:
        response = client.post(f"/api/v1/work-items/{intake}/create-load",
                               json={"approved_fields": parsed}, headers=headers)
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert response.status_code == 409, response.text
    assert _snapshot(engine) == before


def test_p1_02_customer_lookup_outage_blocks_streamlit_create(env):
    """The Inbox page's Create Load button calls create_load_from_inbox_item."""
    engine, _, _ = env
    from services.operations_inbox_service import create_load_from_inbox_item

    intake, parsed = _new_booking_intake(engine)
    before = _snapshot(engine)
    fail = _customer_lookup_outage(engine)
    event.listen(engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(Exception) as raised:
            create_load_from_inbox_item(intake, parsed, request_type="New Booking", subject="New Booking")
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert "lookup_unavailable" in str(raised.value)
    assert _snapshot(engine) == before
