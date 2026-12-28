"""Exercise the reconstructed single-load boundary on synthetic PostgreSQL rows."""
import json
import os
import secrets

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from services.load_matching_service import record_customer_provenance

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


@pytest.mark.skipif(not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"), reason="Requires an isolated disposable PostgreSQL target")
def test_email_commands_fail_closed_and_authorized_controls_persist(monkeypatch):
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    monkeypatch.setenv("SESSION_SECRET_KEY", secrets.token_hex(32))
    monkeypatch.setenv("API_AUTH_DEV_MODE", "false")
    with scratch_database(url):
        engine = get_engine(url)
        email = "dispatcher-ei1a@example.invalid"
        password = secrets.token_hex(20)
        create_user(email=email, display_name="EI-1A Dispatcher", password_hash=hash_password(password), role="dispatcher")
        client = TestClient(app)
        response = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert response.status_code == 200
        headers = {"Authorization": "Bearer " + response.json()["token"]}

        fields = {"Booking Number": "QA-EI1A-123", "Customer": "Synthetic EI Shipper"}

        def intake(raw_text):
            parsed = dict(fields)
            record_customer_provenance(parsed, "", raw_text)  # current-code email record
            with engine.begin() as conn:
                return conn.execute(text("""
                    insert into order_intake (source, raw_text, parsed_data, intake_status)
                    values ('operations_email', :body, cast(:parsed as jsonb), 'Needs Review') returning id
                """), {"body": raw_text, "parsed": json.dumps(parsed)}).scalar_one()

        def snapshot():
            with engine.connect() as conn:
                return [
                    conn.execute(text(f"select to_jsonb(row) from {table} row order by id")).scalars().all()
                    for table in ("loads", "status_events", "order_intake", "documents", "load_communications", "domain_events")
                ]

        # First creation needs a verified customer: the email labels it.
        item = intake("Booking Number: QA-EI1A-123\nCustomer: Synthetic EI Shipper")
        conflict = intake("Booking Number: QA-EI1A-123\nBooking Number: QA-EI1A-456")
        before = snapshot()
        body = {"approved_fields": fields}
        conflict_result = client.post(f"/api/v1/work-items/{conflict}/create-load", json=body, headers=headers)
        assert conflict_result.status_code == 409
        assert "conflicting_identifiers" in conflict_result.json()["error"]["message"]

        def fail_lookup(_conn, _cursor, statement, *_args):
            if "from loads where upper(btrim(booking_number))" in statement:
                raise RuntimeError("synthetic lookup interruption")

        event.listen(engine, "before_cursor_execute", fail_lookup)
        try:
            unavailable = client.post(f"/api/v1/work-items/{item}/create-load", json=body, headers=headers)
        finally:
            event.remove(engine, "before_cursor_execute", fail_lookup)
        assert unavailable.status_code == 409
        assert "lookup_unavailable" in unavailable.json()["error"]["message"]
        assert snapshot() == before

        created = client.post(f"/api/v1/work-items/{item}/create-load", json=body, headers=headers)
        assert created.status_code == 200, created.text
        # Web Inbox contract (PR #30): identifiers are decimal strings in JSON.
        assert isinstance(created.json()["load_id"], str)
        load_id = int(created.json()["load_id"])
        after_create = snapshot()
        assert len(after_create[0]) == len(before[0]) + 1
        retry = client.post(f"/api/v1/work-items/{item}/create-load", json=body, headers=headers)
        assert retry.status_code == 200 and retry.json()["load_id"] == str(load_id)
        assert snapshot() == after_create

        # A mutation needs verified customer evidence: the update email
        # labels its customer (sender-derived evidence alone is weak and is
        # covered as a negative control in test_ei1a_remediation.py).
        update = intake("Booking Number: QA-EI1A-123\nCustomer: Synthetic EI Shipper")
        before_update = snapshot()
        payload = {"load_id": load_id + 1000, "approved_fields": {"Warehouse": "Synthetic Dock"}}
        payload["expected_row_revision"] = current_work_item_revision(engine, update)
        payload["expected_load_row_revision"] = current_load_revision(engine, payload["load_id"])
        rejected = client.post(f"/api/v1/work-items/{update}/update-load", json=payload, headers=headers)
        assert rejected.status_code == 409
        assert snapshot() == before_update
        payload["load_id"] = load_id
        payload["expected_row_revision"] = current_work_item_revision(engine, update)
        payload["expected_load_row_revision"] = current_load_revision(engine, load_id)
        updated = client.post(f"/api/v1/work-items/{update}/update-load", json=payload, headers=headers)
        assert updated.status_code == 200, updated.text
        with engine.connect() as conn:
            assert conn.execute(text("select warehouse from loads where id=:id"), {"id": load_id}).scalar_one() == "Synthetic Dock"
