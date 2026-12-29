"""Adversarial customer-authorization regressions for PR #29 (three P2s):

1. An echoed sender-derived customer must not authorize load mutations.
2. Conflicting explicit customer labels block mutations regardless of order.
3. A completed empty lookup must not permit first creation on unverified
   customer evidence.

Real parser, real FastAPI and real application commands against a
disposable PostgreSQL database. Every rejected action asserts an unchanged
whole-table snapshot, including the confirmation audit table.
"""
import json
import os
import secrets
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from api.main import app
from application.auth.models import Role
from tests.auth_support import human_actor
from application.auth.password import hash_password
from application.exceptions import AuthorizationError, ConflictError
from db_client import get_engine
from repositories.user_repo import create_user
from tests.integration.operations_inbox.harness import (
    ensure_app_user,
    require_scratch_database_url,
    reset_scratch_data,
    reset_scratch_schema,
    scratch_database,
)
from tests.integration.operations_inbox.harness import protected_confirmation, protected_confirmation_kwargs

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

DISPATCHER = human_actor("ei1a-authz@example.invalid", Role.DISPATCHER)
ACCOUNTING = human_actor("ei1a-acct@example.invalid", Role.ACCOUNTING)
SENDER = "Elena Martinez <elena.martinez@example.com>"  # sender-derived customer: "Example"
LOAD_CUSTOMER = "Gulf Coast Retail Distribution"
RESOLVER_SQL = "from loads where upper(btrim(booking_number))"
_TABLES = ("loads", "status_events", "order_intake", "order_intake_drafts", "documents",
           "load_communications", "domain_events", "dispatcher_actions")


@pytest.fixture
def env(monkeypatch):
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    reset_scratch_data(url)
    monkeypatch.setenv("SESSION_SECRET_KEY", secrets.token_hex(32))
    monkeypatch.setenv("API_AUTH_DEV_MODE", "false")
    with scratch_database(url):
        engine = get_engine(url)
        ensure_app_user(engine, DISPATCHER.actor, "dispatcher")
        ensure_app_user(engine, ACCOUNTING.actor, "accounting")  # LC-01B.1
        with engine.begin() as conn:
            conn.execute(text("insert into customers (company_name) values (:name) on conflict do nothing"),
                         [{"name": name} for name in ("Example", LOAD_CUSTOMER, "Another Shipper LLC")])
        client = TestClient(app)
        headers = {}
        for role in ("dispatcher", "accounting"):
            email = f"{role}-{uuid4().hex[:10]}@example.invalid"
            password = secrets.token_hex(20)
            create_user(email=email, display_name=role, password_hash=hash_password(password), role=role)
            login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
            assert login.status_code == 200
            headers[role] = {"Authorization": "Bearer " + login.json()["token"]}
        yield engine, client, headers


def snapshot(engine):
    with engine.connect() as conn:
        return {t: conn.execute(text(f"select to_jsonb(r) from {t} r order by r.id")).scalars().all() for t in _TABLES}


def _intake(engine, body, *, subject="Booking request", request_type="Booking Update", booking=None):
    from services.email_parser import parse_email_text

    parsed = parse_email_text(subject, body, SENDER)
    with engine.begin() as conn:
        return conn.execute(text("""
            insert into order_intake (source, source_subject, source_sender, raw_text, parsed_data,
                                      intake_status, request_type, conversation_key)
            values ('operations_email', :s, :sender, :b, cast(:p as jsonb), 'Synced', :t, :k) returning id
        """), {"s": subject, "sender": SENDER, "b": body, "p": json.dumps(parsed, default=str),
               "t": request_type, "k": booking}).scalar_one(), parsed


def _load(engine, booking, container, customer):
    with engine.begin() as conn:
        return conn.execute(text("""
            insert into loads (booking_number, container_number, customer, status)
            values (:b, :c, :cu, 'Booking Verified') returning id
        """), {"b": booking, "c": container, "cu": customer}).scalar_one()


def _post(client, headers, intake, route, payload):
    # LC-01B.2: an operator acting now sends the target's current version.
    import db_client
    from tests.version_support import with_current_revisions

    with db_client.transaction() as conn:
        payload = with_current_revisions(conn, route, payload, intake)
    return client.post(f"/api/v1/work-items/{intake}/{route}", json=payload, headers=headers)


def _blocked(engine, call, reason):
    before = snapshot(engine)
    response = call()
    assert response.status_code == 409, response.text
    assert reason in response.json()["error"]["message"], response.text
    assert snapshot(engine) == before


def _booking():
    return f"GCR-{uuid4().hex[:5].upper()}{uuid4().int % 10}"


def _update_body(booking):
    return f"Please update the delivery.\nBooking Number: {booking}\nContainer Number: MSCU1234567\n"


# --- 1. Echoed sender-derived customer ---

def test_echoed_sender_customer_cannot_update_even_a_same_named_load(env):
    """The exploit: a load whose customer literally equals the sender-derived
    value. Echoing approved_fields.Customer must not authorize it."""
    engine, client, h = env
    booking = _booking()
    load = _load(engine, booking, "MSCU1234567", "Example")
    intake, parsed = _intake(engine, _update_body(booking))
    assert parsed["Customer"] == "Example"
    for fields in ({"Customer": "Example", "Warehouse": "Echo Dock"},
                   {**{k: v for k, v in parsed.items() if not k.startswith("_")}, "Warehouse": "Echo Dock"}):
        _blocked(engine, lambda: _post(client, h["dispatcher"], intake, "update-load",
                                       {"load_id": load, "approved_fields": fields}), "customer_unconfirmed")
    _blocked(engine, lambda: _post(client, h["dispatcher"], intake, "link-load", {"load_id": load}),
             "customer_unconfirmed")


def test_client_supplied_confirmation_flags_are_ignored(env):
    engine, client, h = env
    booking = _booking()
    load = _load(engine, booking, "MSCU1234567", LOAD_CUSTOMER)
    intake, _ = _intake(engine, _update_body(booking))
    fields = {"Customer": LOAD_CUSTOMER, "customer_confirmed": True, "Customer Confirmed": "yes",
              "_customer_confirmation": {"customer": LOAD_CUSTOMER}, "Warehouse": "Flag Dock"}
    _blocked(engine, lambda: _post(client, h["dispatcher"], intake, "update-load",
                                   {"load_id": load, "approved_fields": fields, "customer_confirmed": True}),
             "customer_unconfirmed")


# --- 2. Conflicting explicit customer labels, both orders ---

@pytest.mark.parametrize("first, second", [("Alpha Imports", "Beta Retail"), ("Beta Retail", "Alpha Imports")])
def test_contradictory_customer_labels_block_every_mutation_in_either_order(env, first, second):
    from services.email_parser import parse_email_text
    from services.operations_inbox_service import build_operations_email_classification

    engine, client, h = env
    booking = _booking()
    load = _load(engine, booking, "MSCU1234567", first)
    body = f"Customer: {first}\nCustomer: {second}\nBooking Number: {booking}\nContainer Number: MSCU1234567\n"
    intake, _ = _intake(engine, body)
    for route, payload in (
        ("update-load", {"load_id": load, "approved_fields": {"Customer": first, "Warehouse": "X"}}),
        ("link-load", {"load_id": load}),
        # The labels name no customer-master record; conflicting evidence is
        # refused before any customer lookup, so the id is explicitly none.
        ("confirm-customer", protected_confirmation(intake, first, customer_id=9223372036854775807)),
    ):
        _blocked(engine, lambda: _post(client, h["dispatcher"], intake, route, payload), "conflicting_customer")

    new_booking = _booking()
    create_intake, _ = _intake(engine, f"Customer: {first}\nCustomer: {second}\nBooking Number: {new_booking}\n",
                               request_type="New Booking")
    _blocked(engine, lambda: _post(client, h["dispatcher"], create_intake, "create-load",
                                   {"approved_fields": {"Booking Number": new_booking, "Customer": first}}),
             "conflicting_customer")

    classification = build_operations_email_classification("Booking request", body, parse_email_text("Booking request", body, SENDER))
    assert classification["load_match_outcome"] == "conflicting_customer"
    assert classification["matched_load_id"] is None


# --- 3. Weak-customer first creation after a completed empty lookup ---

def test_weak_customer_no_match_creation_is_rejected_on_api_and_streamlit_paths(env):
    from services.operations_inbox_service import create_load_from_inbox_item

    engine, client, h = env
    booking = _booking()
    intake, parsed = _intake(engine, f"New booking please.\nBooking Number: {booking}\n",
                             subject=f"New Booking {booking}", request_type="New Booking")
    fields = {"Booking Number": booking, "Customer": parsed["Customer"], "TYPE": "Import"}
    _blocked(engine, lambda: _post(client, h["dispatcher"], intake, "create-load", {"approved_fields": fields}),
             "customer_unconfirmed")
    before = snapshot(engine)
    with pytest.raises(ConflictError, match="customer_unconfirmed"):
        create_load_from_inbox_item(intake, fields, request_type="New Booking")
    assert snapshot(engine) == before


def test_weak_customer_child_approval_requires_server_confirmation(env):
    """The draft carries the sender-derived customer (PR #28's ownership check
    compares parsed evidence with the draft and is preserved unchanged); the
    draft's dispatcher_confirmed_at alone still cannot authorize creation."""
    from application.work_items.customer_confirmation import confirm_work_item_customer
    from application.work_items.movement_commands import approve_container_movements

    engine, _, _ = env
    booking = _booking()
    intake, _ = _intake(engine, f"New booking for 2 containers.\nBooking Number: {booking}\n",
                        subject=f"New Booking {booking}", request_type="New Booking", booking=booking)
    with engine.begin() as conn:
        conn.execute(text("""
            insert into order_intake_drafts (conversation_key, created_from_intake_id, last_intake_id, container_qty,
                dispatcher_confirmed_at, customer, booking_number, service_flow, container_size, draft_status, request_stage)
            values (:b, :i, :i, 2, now(), :c, :b, 'Import', '40HC', 'Ready for Order Review', 'Dispatcher Confirmed Draft')
        """), {"b": booking, "i": intake, "c": "Example"})

    def approve():
        return approve_container_movements(actor=DISPATCHER, intake_id=intake, conversation_key=booking,
                                           expected_quantity=2)
    before = snapshot(engine)
    with pytest.raises(ConflictError, match="customer_unconfirmed"):
        approve()
    assert snapshot(engine) == before

    confirm_work_item_customer(intake, "Example", actor=DISPATCHER, **protected_confirmation_kwargs(intake, "Example"))
    assert len(approve().created_load_ids) == 2


# --- Valid confirmed customers ---

def test_valid_confirmation_authorizes_create_update_and_link(env):
    engine, client, h = env
    booking = _booking()
    create_intake, parsed = _intake(engine, f"New booking please.\nBooking Number: {booking}\n",
                                    subject=f"New Booking {booking}", request_type="New Booking")
    confirmed = _post(client, h["dispatcher"], create_intake, "confirm-customer", protected_confirmation(create_intake, LOAD_CUSTOMER))
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["evidence_status"] == "weak"
    created = _post(client, h["dispatcher"], create_intake, "create-load",
                    {"approved_fields": {"Booking Number": booking, "Customer": LOAD_CUSTOMER, "TYPE": "Import"}})
    assert created.status_code == 200, created.text

    existing_booking = _booking()
    load = _load(engine, existing_booking, "MSCU1234567", LOAD_CUSTOMER)
    update_intake, _ = _intake(engine, _update_body(existing_booking))
    assert _post(client, h["dispatcher"], update_intake, "confirm-customer", protected_confirmation(update_intake, LOAD_CUSTOMER)).status_code == 200
    updated = _post(client, h["dispatcher"], update_intake, "update-load",
                    {"load_id": load, "approved_fields": {"Warehouse": "Confirmed Dock"}})
    assert updated.status_code == 200, updated.text
    linked = _post(client, h["dispatcher"], update_intake, "link-load", {"load_id": load})
    assert linked.status_code == 200, linked.text
    with engine.connect() as conn:
        audit = conn.execute(text("""
            select actor, metadata->>'customer', metadata->>'evidence_status' from dispatcher_actions
            where action_type = 'work_item_customer_confirmed' order by id
        """)).all()
    assert [row[1:] for row in audit] == [(LOAD_CUSTOMER, "weak"), (LOAD_CUSTOMER, "weak")]


def test_confirmation_cannot_cross_into_another_customers_load_or_contradict_a_label(env):
    engine, client, h = env
    booking = _booking()
    load = _load(engine, booking, "MSCU1234567", "Another Shipper LLC")
    intake, _ = _intake(engine, _update_body(booking))
    assert _post(client, h["dispatcher"], intake, "confirm-customer", protected_confirmation(intake, LOAD_CUSTOMER)).status_code == 200
    _blocked(engine, lambda: _post(client, h["dispatcher"], intake, "update-load",
                                   {"load_id": load, "approved_fields": {"Warehouse": "X"}}), "customer_mismatch")
    _blocked(engine, lambda: _post(client, h["dispatcher"], intake, "update-load",
                                   {"load_id": load, "approved_fields": {"Customer": "Another Shipper LLC", "Warehouse": "X"}}),
             "customer_mismatch")

    labeled, _ = _intake(engine, f"Customer: {LOAD_CUSTOMER}\n" + _update_body(_booking()))
    _blocked(engine, lambda: _post(client, h["dispatcher"], labeled, "confirm-customer", protected_confirmation(labeled, "Another Shipper LLC")),
             "customer_evidence_mismatch")


# --- Unauthorized actors ---

def test_unauthorized_actors_cannot_confirm(env):
    from application.work_items.customer_confirmation import confirm_work_item_customer

    engine, client, h = env
    intake, _ = _intake(engine, _update_body(_booking()))
    before = snapshot(engine)
    assert _post(client, h["accounting"], intake, "confirm-customer", protected_confirmation(intake, LOAD_CUSTOMER)).status_code == 403
    assert _post(client, {}, intake, "confirm-customer", protected_confirmation(intake, LOAD_CUSTOMER)).status_code == 401
    with pytest.raises(AuthorizationError):
        confirm_work_item_customer(intake, LOAD_CUSTOMER, actor=ACCOUNTING, **protected_confirmation_kwargs(intake, LOAD_CUSTOMER))
    assert snapshot(engine) == before


# --- Stale evidence ---

def test_confirmation_goes_stale_when_evidence_changes(env):
    engine, client, h = env
    booking = _booking()
    load = _load(engine, booking, "MSCU1234567", LOAD_CUSTOMER)
    intake, _ = _intake(engine, _update_body(booking))
    assert _post(client, h["dispatcher"], intake, "confirm-customer", protected_confirmation(intake, LOAD_CUSTOMER)).status_code == 200
    with engine.begin() as conn:
        conn.execute(text("update order_intake set raw_text = raw_text || 'Updated: new instructions\n' where id=:i"),
                     {"i": intake})
    _blocked(engine, lambda: _post(client, h["dispatcher"], intake, "update-load",
                                   {"load_id": load, "approved_fields": {"Warehouse": "Stale Dock"}}),
             "customer_confirmation_stale")
    assert _post(client, h["dispatcher"], intake, "confirm-customer", protected_confirmation(intake, LOAD_CUSTOMER)).status_code == 200
    assert _post(client, h["dispatcher"], intake, "update-load",
                 {"load_id": load, "approved_fields": {"Warehouse": "Fresh Dock"}}).status_code == 200


# --- Lookup outage ---

def test_lookup_outage_blocks_even_with_a_valid_confirmation(env):
    engine, client, h = env
    booking = _booking()
    load = _load(engine, booking, "MSCU1234567", LOAD_CUSTOMER)
    intake, _ = _intake(engine, _update_body(booking))
    assert _post(client, h["dispatcher"], intake, "confirm-customer", protected_confirmation(intake, LOAD_CUSTOMER)).status_code == 200

    def fail(_conn, _cursor, statement, *_args):
        if RESOLVER_SQL in statement:
            raise RuntimeError("synthetic lookup outage")
    event.listen(engine, "before_cursor_execute", fail)
    try:
        _blocked(engine, lambda: _post(client, h["dispatcher"], intake, "update-load",
                                       {"load_id": load, "approved_fields": {"Warehouse": "X"}}), "lookup_unavailable")
    finally:
        event.remove(engine, "before_cursor_execute", fail)


@pytest.mark.parametrize(
    ("customer", "master_names", "reason"),
    [
        ("Unregistered Shipper", (), "customer_not_found"),
        ("Duplicate Shipper", ("Duplicate Shipper", "duplicate  shipper"), "customer_ambiguous"),
    ],
)
def test_confirmation_requires_one_customer_master_record(env, customer, master_names, reason):
    engine, client, h = env
    if master_names:
        with engine.begin() as conn:
            conn.execute(text("insert into customers (company_name) values (:name) on conflict do nothing"),
                         [{"name": name} for name in master_names])
    intake, _ = _intake(engine, _update_body(_booking()))
    if master_names:
        body = protected_confirmation(intake, customer)
    else:
        # No record: name an id that has none (a deleted record's), directly.
        with engine.begin() as conn:
            gone = conn.execute(text("insert into customers (company_name) values (:n) returning id"),
                                {"n": customer}).scalar_one()
            conn.execute(text("delete from customers where id = :i"), {"i": gone})
        body = protected_confirmation(intake, customer, customer_id=gone)
    _blocked(engine, lambda: _post(client, h["dispatcher"], intake, "confirm-customer", body), reason)


@pytest.mark.parametrize("include_customer", [False, True])
def test_first_create_persists_canonical_confirmation(env, include_customer):
    engine, client, h = env
    booking = _booking()
    intake, _ = _intake(engine, f"Booking Number: {booking}\n", request_type="New Booking")
    confirmed = _post(client, h["dispatcher"], intake, "confirm-customer", protected_confirmation(intake, LOAD_CUSTOMER))
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["customer"] == LOAD_CUSTOMER
    fields = {"Booking Number": booking, "TYPE": "Import"}
    for contradiction in ("Example", "Another Shipper LLC"):
        _blocked(engine, lambda: _post(client, h["dispatcher"], intake, "create-load",
                 {"approved_fields": {**fields, "Customer": contradiction}}), "customer_mismatch")
    if include_customer:
        fields["Customer"] = LOAD_CUSTOMER.lower()
    created = _post(client, h["dispatcher"], intake, "create-load", {"approved_fields": fields})
    assert created.status_code == 200, created.text
    with engine.connect() as conn:
        load = conn.execute(text("select customer, source_movement_slot from loads where source_intake_id=:id"),
                            {"id": intake}).one()
        assert load == (LOAD_CUSTOMER, None)
        bound_id = conn.execute(text("""
            select (metadata->>'customer_id')::int from dispatcher_actions where id=:id
        """), {"id": confirmed.json()["confirmation_id"]}).scalar_one()
        assert bound_id == conn.execute(text("select id from customers where company_name=:name"),
                                        {"name": LOAD_CUSTOMER}).scalar_one()


def test_replaced_customer_master_record_invalidates_confirmation(env):
    engine, client, h = env
    booking = _booking()
    intake, _ = _intake(engine, f"Booking Number: {booking}\n", request_type="New Booking")
    assert _post(client, h["dispatcher"], intake, "confirm-customer", protected_confirmation(intake, LOAD_CUSTOMER)).status_code == 200
    with engine.begin() as conn:
        conn.execute(text("delete from customers where company_name=:name"), {"name": LOAD_CUSTOMER})
        conn.execute(text("insert into customers (company_name) values (:name)"), {"name": LOAD_CUSTOMER})
    _blocked(engine, lambda: _post(client, h["dispatcher"], intake, "create-load",
             {"approved_fields": {"Booking Number": booking, "TYPE": "Import"}}), "customer_confirmation_stale")
