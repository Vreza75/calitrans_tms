"""PR #29 review P2s: Unicode customer identity collision and stale-session
confirmation. Real FastAPI, real commands and a UTF-8 disposable PostgreSQL
database. Every rejection asserts an unchanged whole-table snapshot.

P2-01: Python ``str.upper()`` maps "ß" to "SS" while PostgreSQL ``upper()``
leaves it unchanged, so selecting "Straße Logistics" silently bound the
"Strasse Logistics" master record.
P2-02: session tokens carry the role they were issued with; a disabled or
demoted dispatcher could still record a new authoritative confirmation.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import secrets
import threading
import unicodedata
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from api.main import app
from application.auth.password import hash_password
from application.auth.session_tokens import verify_session_token
from application.exceptions import ConflictError
from db_client import get_engine
from repositories.user_repo import create_user
from tests.integration.operations_inbox.harness import (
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

SENDER = "Elena Martinez <elena.martinez@example.com>"  # weak sender-derived customer
STRASSE_ESZETT = "Straße Logistics"
STRASSE_SS = "Strasse Logistics"
_TABLES = ("loads", "status_events", "order_intake", "order_intake_drafts", "documents",
           "load_communications", "domain_events", "dispatcher_actions", "customers", "app_users")


class Env:
    def __init__(self, engine, client):
        self.engine, self.client = engine, client
        self.headers, self.actors = {}, {}

    def user(self, role):
        email = f"{role}-{uuid4().hex[:10]}@example.invalid"
        password = secrets.token_hex(20)
        create_user(email=email, display_name=role, password_hash=hash_password(password), role=role)
        login = self.client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200, login.text
        # LC-01B.1: the actor exactly as its signed session resolves (human session).
        self.actors[role] = verify_session_token(login.json()["token"])
        self.headers[role] = {"Authorization": "Bearer " + login.json()["token"]}
        return email

    def snapshot(self):
        with self.engine.connect() as conn:
            return {t: conn.execute(text(f"select to_jsonb(r) from {t} r order by r.id")).scalars().all()
                    for t in _TABLES}

    def customer(self, name):
        with self.engine.begin() as conn:
            return conn.execute(text("insert into customers (company_name) values (:n) returning id"),
                                {"n": name}).scalar_one()

    def intake(self, body, *, request_type="Booking Update", booking=None):
        from services.email_parser import parse_email_text

        parsed = parse_email_text("Booking request", body, SENDER)
        with self.engine.begin() as conn:
            return conn.execute(text("""
                insert into order_intake (source, source_subject, source_sender, raw_text, parsed_data,
                                          intake_status, request_type, conversation_key)
                values ('operations_email', 'Booking request', :sender, :b, cast(:p as jsonb), 'Synced', :t, :k)
                returning id
            """), {"sender": SENDER, "b": body, "p": json.dumps(parsed, default=str), "t": request_type,
                   "k": booking}).scalar_one()

    def load(self, booking, customer, container="MSCU1234567"):
        with self.engine.begin() as conn:
            return conn.execute(text("""
                insert into loads (booking_number, container_number, customer, status)
                values (:b, :n, :c, 'Booking Verified') returning id
            """), {"b": booking, "n": container, "c": customer}).scalar_one()

    def post(self, intake, route, payload, role="dispatcher"):
        # LC-01B.2: an operator acting now sends the target's current version
        # (tests/version_support.py); a test that sets one keeps its own.
        from tests.version_support import with_current_revisions

        payload = with_current_revisions(self.engine, route, payload, intake)
        return self.client.post(f"/api/v1/work-items/{intake}/{route}", json=payload,
                                headers=self.headers.get(role, {}))

    def blocked(self, call, status, reason=None):
        before = self.snapshot()
        response = call()
        assert response.status_code == status, response.text
        if reason:
            assert reason in response.text, response.text
        assert self.snapshot() == before

    def confirmations(self):
        with self.engine.connect() as conn:
            return conn.execute(text("""
                select actor, metadata->>'customer' as customer, (metadata->>'customer_id')::int as customer_id
                from dispatcher_actions where action_type = 'work_item_customer_confirmed' order by id
            """)).mappings().all()


@pytest.fixture
def env(monkeypatch):
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    reset_scratch_data(url)
    monkeypatch.setenv("SESSION_SECRET_KEY", secrets.token_hex(32))
    monkeypatch.setenv("API_AUTH_DEV_MODE", "false")
    with scratch_database(url):
        engine = get_engine(url)
        with engine.begin() as conn:
            assert conn.execute(text("show server_encoding")).scalar_one() == "UTF8"
            # customers is not in the harness reset set; this database is disposable.
            conn.execute(text("truncate customers restart identity cascade"))
        e = Env(engine, TestClient(app))
        e.user("dispatcher")
        e.user("accounting")
        yield e


def _booking():
    return f"GCR-{uuid4().hex[:5].upper()}{uuid4().int % 10}"


def _weak_update(booking):
    return f"Please update the delivery.\nBooking Number: {booking}\nContainer Number: MSCU1234567\n"


# --- P2-01: Unicode customer identity ---

@pytest.mark.parametrize("selected, other", [(STRASSE_ESZETT, STRASSE_SS), (STRASSE_SS, STRASSE_ESZETT)])
def test_strasse_variants_are_distinct_master_customers(env, selected, other):
    selected_id, other_id = env.customer(selected), env.customer(other)
    intake = env.intake(_weak_update(_booking()))
    response = env.post(intake, "confirm-customer", protected_confirmation(intake, selected))
    assert response.status_code == 200, response.text
    assert response.json()["customer"] == selected
    [row] = env.confirmations()
    assert (row["customer"], row["customer_id"]) == (selected, selected_id)
    assert row["customer_id"] != other_id


@pytest.mark.parametrize("typed", [
    "  gulf   coast retail DISTRIBUTION ",          # ASCII case and whitespace
    "Gulf Coast\tRetail\nDistribution",            # mixed whitespace
])
def test_case_and_whitespace_variants_of_a_selected_record_are_refused(env, typed):
    # EI-1A-WEB-01-FINAL-CLOSURE: a confirmation selects a record by id and
    # carries its name exactly as presented; a variant spelling is not the
    # presented identity, even if it denotes the same record.
    record = env.customer("Gulf Coast Retail Distribution")
    intake = env.intake(_weak_update(_booking()))
    env.blocked(lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, typed, customer_id=record)),
                409, "customer_identity_changed")
    response = env.post(intake, "confirm-customer", protected_confirmation(intake, "Gulf Coast Retail Distribution"))
    assert response.status_code == 200, response.text
    assert response.json()["customer"] == "Gulf Coast Retail Distribution"
    assert env.confirmations()[0]["customer_id"] == record


def test_only_the_presented_unicode_form_confirms_and_compatibility_forms_do_not_match(env):
    composed = unicodedata.normalize("NFC", "Café Société")
    record = env.customer(composed)
    intake = env.intake(_weak_update(_booking()))
    decomposed = unicodedata.normalize("NFD", composed)
    assert decomposed != composed
    # Canonically equivalent, but not the name as presented: refused.
    env.blocked(lambda: env.post(intake, "confirm-customer",
                                 protected_confirmation(intake, decomposed, customer_id=record)),
                409, "customer_identity_changed")
    response = env.post(intake, "confirm-customer", protected_confirmation(intake, composed))
    assert response.status_code == 200, response.text
    assert env.confirmations()[0]["customer_id"] == record
    # A compatibility ligature is a different identity, not a silent match:
    # the name does not denote the record at all, and naming it against
    # that record is refused.
    ligature = env.customer("ﬁne Freight")
    assert _identity_matches(env, "fine Freight") == []
    env.blocked(lambda: env.post(intake, "confirm-customer",
                                 protected_confirmation(intake, "fine Freight", customer_id=ligature)),
                409, "customer_identity_changed")


def test_non_ascii_case_variant_is_not_silently_bound(env):
    record = env.customer("Ölwerk Transport")
    intake = env.intake(_weak_update(_booking()))
    assert _identity_matches(env, "ölwerk transport") == []
    env.blocked(lambda: env.post(intake, "confirm-customer",
                                 protected_confirmation(intake, "ölwerk transport", customer_id=record)),
                409, "customer_identity_changed")


def _identity_matches(env, name):
    from repositories import customer_confirmation_repo

    with env.engine.connect() as conn:
        return [int(m["id"]) for m in customer_confirmation_repo.find_customer_matches(conn, name)]


def test_customer_not_found_is_decided_by_the_submitted_id(env):
    """Direct: an id with no customer-master record is customer_not_found,
    whatever name accompanies it - a deleted record's former name included."""
    gone = env.customer("Departed Shipper LLC")
    with env.engine.begin() as conn:
        conn.execute(text("delete from customers where id = :i"), {"i": gone})
    intake = env.intake(_weak_update(_booking()))
    for customer_id, name in ((gone, "Departed Shipper LLC"), (9223372036854775807, "Departed Shipper LLC")):
        env.blocked(lambda: env.post(intake, "confirm-customer",
                                     protected_confirmation(intake, name, customer_id=customer_id)),
                    409, "customer_not_found")
    assert env.confirmations() == []


@pytest.mark.parametrize("name", ["", "   ", "\t\n", "\u00a0"])
def test_empty_or_whitespace_only_customer_name_is_refused(env, name):
    env.customer("Gulf Coast Retail Distribution")
    intake = env.intake(_weak_update(_booking()))
    body = {**protected_confirmation(intake, "Gulf Coast Retail Distribution"), "customer": name}
    env.blocked(lambda: env.post(intake, "confirm-customer", body), 422)
    assert env.confirmations() == []


def test_command_refuses_a_blank_customer_name(env):
    from application.auth.models import AuthenticatedActor, Role
    from application.exceptions import ValidationError
    from application.work_items.customer_confirmation import confirm_work_item_customer

    env.customer("Gulf Coast Retail Distribution")
    intake = env.intake(_weak_update(_booking()))
    kwargs = protected_confirmation_kwargs(intake, "Gulf Coast Retail Distribution")
    actor = AuthenticatedActor("dispatcher@example.invalid", Role.DISPATCHER)
    before = env.snapshot()
    for name in ("", "   ", "\t\n", "\u00a0"):
        with pytest.raises(ValidationError, match="customer is required"):
            confirm_work_item_customer(intake, name, actor=actor, **kwargs)
    assert env.snapshot() == before


@pytest.mark.parametrize("names, typed", [
    (["ACME Freight", "Acme   Freight"], "ACME Freight"),
    (["Café Société", unicodedata.normalize("NFD", "Café Société")], "Café Société"),
])
def test_ambiguous_customer_identities_are_rejected(env, names, typed):
    # Selecting either record by its exact name is refused while another
    # record shares its identity key.
    for name in names:
        env.customer(name)
    intake = env.intake(_weak_update(_booking()))
    env.blocked(lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, typed)), 409, "customer_ambiguous")


def test_client_supplied_customer_id_cannot_steer_and_role_is_ignored(env):
    eszett, ss = env.customer(STRASSE_ESZETT), env.customer(STRASSE_SS)
    intake = env.intake(_weak_update(_booking()))
    # EI-1A-WEB-01-FINAL-CLOSURE: every field of the protected selection is
    # required; a name-only or incomplete request is refused (422), and an id
    # that is not the named record's is refused (409). Neither writes.
    full = protected_confirmation(intake, STRASSE_ESZETT)
    for missing in ("customer", "customer_id", "expected_revision", "expected_evidence_fingerprint"):
        partial = {k: v for k, v in full.items() if k != missing}
        assert env.post(intake, "confirm-customer", partial).status_code == 422, missing
    assert env.post(intake, "confirm-customer", {"customer": STRASSE_ESZETT}).status_code == 422
    steered = env.post(intake, "confirm-customer", {**full, "customer_id": str(ss)})
    assert steered.status_code == 409 and "(customer_identity_changed)" in steered.text, steered.text
    assert env.confirmations() == []
    # Role and confirmation flags remain ignored.
    response = env.post(intake, "confirm-customer", {**full, "role": "admin", "confirmed": True})
    assert response.status_code == 200, response.text
    assert env.confirmations()[0]["customer_id"] == eszett


def test_confirmed_eszett_customer_cannot_reach_the_ss_customers_load(env):
    env.customer(STRASSE_ESZETT)
    env.customer(STRASSE_SS)
    booking = _booking()
    load = env.load(booking, STRASSE_SS)
    intake = env.intake(_weak_update(booking))
    assert env.post(intake, "confirm-customer", protected_confirmation(intake, STRASSE_ESZETT)).status_code == 200
    env.blocked(lambda: env.post(intake, "update-load", {"load_id": load, "approved_fields": {"Warehouse": "X"}}),
                409, "customer_mismatch")
    env.blocked(lambda: env.post(intake, "update-load",
                                 {"load_id": load, "approved_fields": {"Customer": STRASSE_SS, "Warehouse": "X"}}),
                409, "customer_mismatch")


def test_contradictory_eszett_and_ss_labels_are_conflicting(env):
    body = f"Customer: {STRASSE_ESZETT}\nCustomer: {STRASSE_SS}\nBooking Number: {_booking()}\n"
    intake = env.intake(body)
    env.customer(STRASSE_ESZETT)
    env.blocked(lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, STRASSE_ESZETT)), 409,
                "conflicting_customer")


def test_single_load_persists_the_confirmed_canonical_customer(env):
    env.customer(STRASSE_SS)
    eszett = env.customer(STRASSE_ESZETT)
    booking = _booking()
    intake = env.intake(f"New booking.\nBooking Number: {booking}\n", request_type="New Booking")
    env.blocked(lambda: env.post(intake, "confirm-customer",
                                 protected_confirmation(intake, "  straße   LOGISTICS ", customer_id=eszett)),
                409, "customer_identity_changed")
    assert env.post(intake, "confirm-customer", protected_confirmation(intake, STRASSE_ESZETT)).status_code == 200
    created = env.post(intake, "create-load", {"approved_fields": {"Booking Number": booking, "TYPE": "Import"}})
    assert created.status_code == 200, created.text
    with env.engine.connect() as conn:
        assert conn.execute(text("select customer from loads where id=:i"),
                            {"i": created.json()["load_id"]}).scalar_one() == STRASSE_ESZETT
    assert env.confirmations()[0]["customer_id"] == eszett


def _draft(env, intake, booking, customer, quantity=2):
    with env.engine.begin() as conn:
        conn.execute(text("""
            insert into order_intake_drafts (conversation_key, created_from_intake_id, last_intake_id, container_qty,
                dispatcher_confirmed_at, customer, booking_number, service_flow, container_size, draft_status,
                request_stage)
            values (:b, :i, :i, :q, now(), :c, :b, 'Import', '40HC', 'Ready for Order Review',
                    'Dispatcher Confirmed Draft')
        """), {"b": booking, "i": intake, "q": quantity, "c": customer})


def test_child_loads_persist_the_confirmed_canonical_customer_and_reject_the_ss_draft(env):
    from application.work_items.customer_confirmation import confirm_work_item_customer
    from application.work_items.movement_commands import approve_container_movements

    env.customer(STRASSE_SS)
    env.customer(STRASSE_ESZETT)
    actor = env.actors["dispatcher"]

    booking = _booking()
    intake = env.intake(f"New booking.\nBooking Number: {booking}\n", request_type="New Booking", booking=booking)
    _draft(env, intake, booking, STRASSE_SS)
    confirm_work_item_customer(intake, STRASSE_ESZETT, actor=actor, **protected_confirmation_kwargs(intake, STRASSE_ESZETT))
    before = env.snapshot()
    with pytest.raises(ConflictError, match="ownership evidence differs"):
        approve_container_movements(actor=actor, intake_id=intake, conversation_key=booking, expected_quantity=2)
    assert env.snapshot() == before

    booking = _booking()
    intake = env.intake(f"New booking.\nBooking Number: {booking}\n", request_type="New Booking", booking=booking)
    _draft(env, intake, booking, STRASSE_ESZETT)
    confirm_work_item_customer(intake, STRASSE_ESZETT, actor=actor, **protected_confirmation_kwargs(intake, STRASSE_ESZETT))
    approve_container_movements(actor=actor, intake_id=intake, conversation_key=booking, expected_quantity=2)
    with env.engine.connect() as conn:
        customers = conn.execute(text("select customer from loads where source_intake_id=:i order by id"),
                                 {"i": intake}).scalars().all()
    assert customers == [STRASSE_ESZETT, STRASSE_ESZETT]


# --- P2-02: stale sessions ---

def _set_user(env, email, *, active=None, role=None):
    with env.engine.begin() as conn:
        if active is not None:
            conn.execute(text("update app_users set is_active=:a where lower(email)=lower(:e)"), {"a": active, "e": email})
        if role is not None:
            conn.execute(text("update app_users set role=:r where lower(email)=lower(:e)"), {"r": role, "e": email})


@pytest.mark.parametrize("change", [{"active": False}, {"role": "accounting"}])
def test_disabled_or_demoted_dispatcher_with_unexpired_session_cannot_confirm(env, change):
    env.customer("Gulf Coast Retail Distribution")
    intake = env.intake(_weak_update(_booking()))
    _set_user(env, env.actors["dispatcher"].actor, **change)
    env.blocked(lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, "Gulf Coast Retail Distribution")), 403)


def test_active_dispatcher_confirms_and_accounting_and_anonymous_are_denied(env):
    env.customer("Gulf Coast Retail Distribution")
    intake = env.intake(_weak_update(_booking()))
    env.blocked(lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, "Gulf Coast Retail Distribution"),
                                 role="accounting"), 403)
    env.blocked(lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, "Gulf Coast Retail Distribution"),
                                 role="anonymous"), 401)
    assert env.post(intake, "confirm-customer", protected_confirmation(intake, "Gulf Coast Retail Distribution")).status_code == 200


def test_existing_valid_historical_confirmation_survives_later_account_change(env):
    """Durable historical-confirmation policy is unchanged: a confirmation
    recorded while the account was active and authorized stays valid."""
    env.customer("Gulf Coast Retail Distribution")
    booking = _booking()
    load = env.load(booking, "Gulf Coast Retail Distribution")
    intake = env.intake(_weak_update(booking))
    assert env.post(intake, "confirm-customer", protected_confirmation(intake, "Gulf Coast Retail Distribution")).status_code == 200
    _set_user(env, env.actors["dispatcher"].actor, active=False)
    other = env.user("dispatcher")
    assert other
    updated = env.post(intake, "update-load", {"load_id": load, "approved_fields": {"Warehouse": "Historic Dock"}})
    assert updated.status_code == 200, updated.text


def test_concurrent_confirmation_and_creation_never_persist_an_unconfirmed_customer(env):
    env.customer(STRASSE_SS)
    env.customer(STRASSE_ESZETT)
    booking = _booking()
    intake = env.intake(f"New booking.\nBooking Number: {booking}\n", request_type="New Booking")
    barrier = threading.Barrier(2)

    def confirm():
        barrier.wait()
        return env.post(intake, "confirm-customer", protected_confirmation(intake, STRASSE_ESZETT)).status_code

    def create():
        barrier.wait()
        return env.post(intake, "create-load", {"approved_fields": {"Booking Number": booking, "TYPE": "Import"}})

    with ThreadPoolExecutor(2) as pool:
        confirmed, created = pool.submit(confirm), pool.submit(create)
    assert confirmed.result() == 200
    created = created.result()
    with env.engine.connect() as conn:
        rows = conn.execute(text("select customer from loads where source_intake_id=:i"), {"i": intake}).scalars().all()
    if created.status_code == 200:
        assert rows == [STRASSE_ESZETT]
    else:
        assert created.status_code == 409 and "customer_unconfirmed" in created.text and rows == []
        retry = env.post(intake, "create-load", {"approved_fields": {"Booking Number": booking, "TYPE": "Import"}})
        assert retry.status_code == 200, retry.text
        with env.engine.connect() as conn:
            assert conn.execute(text("select customer from loads where source_intake_id=:i"),
                                {"i": intake}).scalars().all() == [STRASSE_ESZETT]
