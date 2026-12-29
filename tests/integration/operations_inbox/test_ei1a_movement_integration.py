"""EI-1A matching safeguards integrated with PR #28 child-movement approval.

Every blocked operation asserts an unchanged whole-table snapshot of the
run-owned disposable database.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import secrets
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from services.load_matching_service import record_customer_provenance

from tests.version_support import with_current_revisions
from api.main import app
from application.auth.models import Role
from tests.auth_support import human_actor
from application.auth.password import hash_password
from application.exceptions import ConflictError
from application.work_items.movement_commands import approve_container_movements
from db_client import get_engine
from repositories.user_repo import create_user
from tests.integration.operations_inbox.harness import (
    ensure_app_user,
    require_scratch_database_url,
    reset_scratch_schema,
    scratch_database,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

CUSTOMER = "Synthetic EI Shipper"
DISPATCHER = human_actor("ei1a-movements@example.invalid", Role.DISPATCHER)
RESOLVER_SQL = "from loads where upper(btrim(booking_number))"
_TABLES = (
    "loads", "status_events", "order_intake", "order_intake_drafts",
    "documents", "load_communications", "domain_events",
)


class Booking:
    def __init__(self, engine, booking, intake):
        self.engine, self.booking, self.intake = engine, booking, intake
        self.parsed = {"Customer": CUSTOMER, "Booking Number": booking, "TYPE": "Export"}

    def snapshot(self):
        with self.engine.connect() as conn:
            return {t: conn.execute(text(f"select to_jsonb(r) from {t} r order by r.id")).scalars().all()
                    for t in _TABLES}

    def approve(self, quantity=4):
        return approve_container_movements(
            actor=DISPATCHER, intake_id=self.intake, conversation_key=self.booking, expected_quantity=quantity,
        )

    def rejected(self, call, match):
        before = self.snapshot()
        with pytest.raises(ConflictError, match=match):
            call()
        assert self.snapshot() == before

    def load(self, booking=None, customer=CUSTOMER):
        with self.engine.begin() as conn:
            return conn.execute(text("""
                insert into loads (booking_number, customer, status) values (:b, :c, 'New') returning id
            """), {"b": booking or self.booking, "c": customer}).scalar_one()

    def children(self):
        with self.engine.connect() as conn:
            return conn.execute(text("""
                select id, source_intake_id, source_movement_slot, parent_booking_key, container_sequence
                from loads where source_intake_id = :i order by source_movement_slot nulls first
            """), {"i": self.intake}).mappings().all()


def _make(engine, *, booking=None, body=None, parsed_extra=None):
    booking = booking or f"EI-{uuid4().hex[:8].upper()}"
    parsed = {"Customer": CUSTOMER, "Booking Number": booking, "TYPE": "Export", **(parsed_extra or {})}
    body = body or f"New booking\nBooking Number: {booking}\nCustomer: {CUSTOMER}\n"
    # A current-code email record: the provenance markers ingestion writes.
    record_customer_provenance(parsed, "New Booking", body)
    with engine.begin() as conn:
        intake = conn.execute(text("""
            insert into order_intake (source, source_subject, raw_text, parsed_data, intake_status,
                                      request_type, conversation_key)
            values ('operations_email', 'New Booking', :body, cast(:parsed as jsonb), 'Synced',
                    'New Booking', :b) returning id
        """), {"body": body, "parsed": json.dumps(parsed), "b": booking}).scalar_one()
        conn.execute(text("""
            insert into order_intake_drafts (conversation_key, created_from_intake_id, last_intake_id,
                container_qty, dispatcher_confirmed_at, customer, booking_number, service_flow, container_size,
                draft_status, request_stage)
            values (:b, :i, :i, 4, now(), :c, :b, 'Export', '40HC', 'Ready for Order Review', 'Dispatcher Confirmed Draft')
        """), {"b": booking, "i": intake, "c": CUSTOMER})
    return Booking(engine, booking, intake)


@pytest.fixture
def engine():
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    with scratch_database(url):
        engine = get_engine(url)
        ensure_app_user(engine, DISPATCHER.actor, "dispatcher")  # LC-01B.1: current account
        yield engine


@pytest.fixture
def booking(engine):
    return _make(engine)


@pytest.fixture
def api(engine, monkeypatch):
    monkeypatch.setenv("SESSION_SECRET_KEY", secrets.token_hex(32))
    monkeypatch.setenv("API_AUTH_DEV_MODE", "false")
    email = f"dispatcher-{uuid4().hex[:10]}@example.invalid"
    password = secrets.token_hex(20)
    create_user(email=email, display_name="EI Integration", password_hash=hash_password(password), role="dispatcher")
    client = TestClient(app)
    login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    return client, {"Authorization": "Bearer " + login.json()["token"]}


def _count_resolver_lookups(engine):
    seen = []

    def spy(_conn, _cursor, statement, *_args):
        if RESOLVER_SQL in statement:
            seen.append(statement)
    event.listen(engine, "before_cursor_execute", spy)
    return seen, lambda: event.remove(engine, "before_cursor_execute", spy)


# --- Child approval: EI-1A matching enforced before first-approval writes ---

def test_four_children_have_stable_slots_direct_provenance_and_lookup_free_retry(booking):
    lookups, stop = _count_resolver_lookups(booking.engine)
    try:
        first = booking.approve()
        assert len(lookups) == 1, "first approval must run the authoritative email match once"
        rows = booking.children()
        assert [r["source_movement_slot"] for r in rows] == [1, 2, 3, 4]
        assert all(r["source_intake_id"] == booking.intake and r["parent_booking_key"] == booking.booking
                   and r["container_sequence"] == r["source_movement_slot"] for r in rows)
        assert first.load_ids_by_slot == {r["source_movement_slot"]: r["id"] for r in rows}

        lookups.clear()
        before = booking.snapshot()
        retry = booking.approve()
        assert retry.load_ids_by_slot == first.load_ids_by_slot and retry.created_load_ids == ()
        assert booking.snapshot() == before
        assert lookups == [], "exact retry must not perform a fresh lookup"
    finally:
        stop()


def test_child_approval_rejects_conflicting_booking_labels(engine):
    """P1-01 at the child boundary: the parsed/draft booking is the first
    label, but the email also carries EI-5202."""
    booking = f"EI-{uuid4().hex[:8].upper()}"
    b = _make(engine, booking=booking,
              body=f"New booking\nBooking Number: {booking}\nBooking Number: EI-5202\nCustomer: {CUSTOMER}\n")
    b.rejected(b.approve, "conflicting_identifiers")


def test_child_approval_rejects_during_lookup_outage(booking):
    def fail(_conn, _cursor, statement, *_args):
        if RESOLVER_SQL in statement:
            raise RuntimeError("synthetic customer-scoped lookup outage")
    event.listen(booking.engine, "before_cursor_execute", fail)
    try:
        booking.rejected(booking.approve, "lookup_unavailable")
    finally:
        event.remove(booking.engine, "before_cursor_execute", fail)


@pytest.mark.parametrize("existing, outcome", [
    ([CUSTOMER], "unique_match"),
    ([CUSTOMER, CUSTOMER], "ambiguous"),
    (["Another Shipper"], "customer_mismatch"),
])
def test_child_approval_rejects_when_booking_already_matches_loads(booking, existing, outcome):
    for customer in existing:
        booking.load(customer=customer)
    booking.rejected(booking.approve, outcome)


def test_child_approval_rejects_unresolved_customer_evidence(booking):
    """No customer claim anywhere (parsed or labeled) and no server-side
    confirmation: the draft's customer cannot authorize creation."""
    with booking.engine.begin() as conn:
        conn.execute(text("update order_intake set parsed_data = parsed_data - 'Customer', "
                          "raw_text = replace(raw_text, :label, '') where id=:i"),
                     {"i": booking.intake, "label": f"Customer: {CUSTOMER}\n"})
    booking.rejected(booking.approve, "customer_unconfirmed")


def test_pr28_request_type_and_link_safeguards_still_precede_matching(booking):
    lookups, stop = _count_resolver_lookups(booking.engine)
    try:
        with booking.engine.begin() as conn:
            conn.execute(text("update order_intake set request_type='Quote Request' where id=:i"), {"i": booking.intake})
        booking.rejected(booking.approve, "request type 'Quote Request'")
        assert lookups == []
    finally:
        stop()


# --- Single-load versus child-mode ---

def test_single_load_create_after_child_approval_is_rejected_without_writes(booking, api):
    from services.order_intake import create_load_from_intake_with_status

    booking.approve()
    booking.rejected(lambda: create_load_from_intake_with_status(booking.intake, booking.parsed),
                     "container movements")
    client, headers = api
    before = booking.snapshot()
    response = client.post(f"/api/v1/work-items/{booking.intake}/create-load",
                           json={"approved_fields": booking.parsed}, headers=headers)
    assert response.status_code == 409, response.text
    assert booking.snapshot() == before


def test_child_approval_after_single_load_is_rejected_without_writes(booking, api):
    client, headers = api
    created = client.post(f"/api/v1/work-items/{booking.intake}/create-load",
                          json={"approved_fields": booking.parsed}, headers=headers)
    assert created.status_code == 200, created.text
    booking.rejected(booking.approve, "different approval")


def test_single_load_retry_is_scoped_to_slotless_row(booking, api):
    client, headers = api
    first = client.post(f"/api/v1/work-items/{booking.intake}/create-load",
                        json={"approved_fields": booking.parsed}, headers=headers)
    assert first.status_code == 200, first.text
    before = booking.snapshot()
    lookups, stop = _count_resolver_lookups(booking.engine)
    try:
        retry = client.post(f"/api/v1/work-items/{booking.intake}/create-load",
                            json={"approved_fields": booking.parsed}, headers=headers)
    finally:
        stop()
    assert retry.status_code == 200 and retry.json()["load_id"] == first.json()["load_id"]
    assert booking.snapshot() == before and lookups == []
    assert [r["source_movement_slot"] for r in booking.children()] == [None]


def test_concurrent_single_and_child_approval_leave_exactly_one_mode(booking):
    from services.order_intake import create_load_from_intake_with_status

    barrier = Barrier(2)

    def child():
        barrier.wait()
        return booking.approve()

    def single():
        barrier.wait()
        return create_load_from_intake_with_status(booking.intake, booking.parsed)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(child), pool.submit(single)]
    outcomes = []
    for future in futures:
        try:
            future.result()
            outcomes.append("ok")
        except ConflictError:
            outcomes.append("conflict")
    assert sorted(outcomes) == ["conflict", "ok"]
    slots = [r["source_movement_slot"] for r in booking.children()]
    assert slots in ([None], [1, 2, 3, 4])


# --- Follow-up email, explicit link and document entry points on child loads ---

def _follow_up(engine, booking, body=None):
    parsed = {"Customer": CUSTOMER, "Booking Number": booking}
    body = body or f"Booking Number: {booking}\nWarehouse: Other Dock"
    # A current-code email record: the provenance markers ingestion writes.
    record_customer_provenance(parsed, "Re: booking", body)
    with engine.begin() as conn:
        return conn.execute(text("""
            insert into order_intake (source, source_subject, raw_text, parsed_data, intake_status, request_type)
            values ('operations_email', 'Re: booking', :body, cast(:p as jsonb), 'Synced', 'Booking Update')
            returning id
        """), {"body": body, "p": json.dumps(parsed)}).scalar_one()


def test_follow_up_update_and_explicit_link_to_one_child_are_ambiguous(booking, api):
    client, headers = api
    first = booking.approve()
    child = first.load_ids_by_slot[2]
    follow = _follow_up(booking.engine, booking.booking)
    for route, payload in (
        ("update-load", {"load_id": child, "approved_fields": {"Warehouse": "Other Dock"}}),
        ("link-load", {"load_id": child}),
    ):
        before = booking.snapshot()
        payload = with_current_revisions(booking.engine, route, payload, follow)  # opened and selected just now
        response = client.post(f"/api/v1/work-items/{follow}/{route}", json=payload, headers=headers)
        assert response.status_code == 409, (route, response.text)
        assert "ambiguous" in response.json()["error"]["message"]
        assert booking.snapshot() == before


def test_document_attachment_update_guard_rejects_ambiguous_child_target(booking):
    """render_operations_pdf_panel's 'Update Matched Load' runs this guard in
    the same transaction as update_load_from_operations_pdf."""
    from application.work_items.email_matching import require_email_load_match
    from db_client import transaction

    first = booking.approve()
    follow = _follow_up(booking.engine, booking.booking)

    def update():
        with transaction() as conn:
            require_email_load_match(conn, follow, approved_fields={"Warehouse": "Doc Dock"},
                                     load_id=first.load_ids_by_slot[1])

    booking.rejected(update, "ambiguous")


# --- Full pending-draft Streamlit panel on email-sourced bookings ---

def _run_panel(b):
    from unittest import mock

    import streamlit as st
    from streamlit.testing.v1 import AppTest

    script = """
import streamlit as st
from pages_app.operations_inbox import _render_active_pending_order_draft_panel
_render_active_pending_order_draft_panel(
    selected_id=st.session_state.intake_id,
    selected_conversation_key=st.session_state.group,
    matched_load_id=None,
    final_decision={"queue": "New Orders", "work_type": "New Booking"},
    subject="New Booking",
    sender="customer@example.invalid",
)
"""
    app = AppTest.from_string(script, default_timeout=15)
    app.session_state["intake_id"] = b.intake
    app.session_state["group"] = b.booking
    app.session_state["calitrans_authenticated_actor"] = DISPATCHER
    real_expander = st.expander

    def _open(label, *args, **kwargs):
        container = real_expander(label, *args, **kwargs)
        container.open = True
        return container

    with mock.patch.object(st, "expander", _open):
        app.run()
        assert not app.exception
        app.button(key=f"create_child_container_work_orders_{b.intake}_{b.booking}").click().run()
        assert not app.exception
    return app


def test_streamlit_panel_blocks_conflicting_label_email_with_zero_writes(engine):
    booking = f"EI-{uuid4().hex[:8].upper()}"
    b = _make(engine, booking=booking,
              body=f"New booking\nBooking Number: {booking}\nBooking Number: EI-5202\nCustomer: {CUSTOMER}\n")
    before = b.snapshot()
    app = _run_panel(b)
    assert any("conflicting_identifiers" in e.value for e in app.error), [e.value for e in app.error]
    assert b.snapshot() == before


def test_streamlit_panel_approves_valid_email_booking_into_four_children(booking):
    app = _run_panel(booking)
    assert not app.error
    assert [r["source_movement_slot"] for r in booking.children()] == [1, 2, 3, 4]
