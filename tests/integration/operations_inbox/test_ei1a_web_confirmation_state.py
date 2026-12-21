"""EI-1A-WEB-01: the read-only customer confirmation state the Web Inbox
shows, and the existing confirm-customer command it drives.

Real parser, real FastAPI, real application commands, disposable PostgreSQL.
The state endpoint must agree with the command path: every candidate it
offers is one confirm-customer accepts, and nothing it withholds is
accepted. Rejected confirmations leave every table unchanged.
"""
import json
import os
import secrets
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from api.main import app
from application.auth.password import hash_password
from db_client import get_engine
from repositories.user_repo import create_user
from tests.integration.operations_inbox.harness import (
    protected_confirmation,
    require_scratch_database_url,
    reset_scratch_data,
    reset_scratch_schema,
    scratch_database,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

SENDER = "Elena Martinez <elena.martinez@example.com>"  # sender-derived (weak) customer: "Example"
CUSTOMERS = ("Example", "Gulf Coast Retail Distribution", "Another Shipper LLC")
TABLES = ("loads", "status_events", "order_intake", "order_intake_drafts", "documents",
          "load_communications", "domain_events", "dispatcher_actions", "customers")
ADJ_A, ADJ_B = 9007199254740993, 9007199254740994  # 2^53 + 1, + 2: beyond exact JavaScript integers
ADJ_ITEM_1, ADJ_ITEM_2 = 9007199254740995, 9007199254740996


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
            # Isolation: the customer master is not among the harness's reset
            # tables, so each test starts from exactly these records and can
            # assert the exact candidate set.
            conn.execute(text("delete from customers"))
            conn.execute(text("insert into customers (company_name) values (:name)"),
                         [{"name": name} for name in CUSTOMERS])
        client = TestClient(app)
        headers = {}
        for role in ("dispatcher", "manager", "accounting"):
            email = f"{role}-{uuid4().hex[:10]}@example.invalid"
            password = secrets.token_hex(20)
            create_user(email=email, display_name=role, password_hash=hash_password(password), role=role)
            login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
            assert login.status_code == 200
            headers[role] = {"Authorization": "Bearer " + login.json()["token"]}
        yield engine, client, headers


def snapshot(engine):
    with engine.connect() as conn:
        return {t: conn.execute(text(f"select to_jsonb(r) from {t} r order by r.id")).scalars().all() for t in TABLES}


def intake(engine, body, *, subject="New booking", sender=SENDER, source="operations_email", item_id=None,
           request_type="New Booking", provenance=True):
    from services.email_parser import parse_email_text
    from services.load_matching_service import record_customer_provenance

    parsed = parse_email_text(subject, body, sender)
    if provenance:  # a current-code email record (raw spellings kept)
        record_customer_provenance(parsed, subject, body)
    with engine.begin() as conn:
        return int(conn.execute(text(f"""
            insert into order_intake ({'id, ' if item_id else ''}source, source_subject, source_sender, raw_text,
                                      parsed_data, intake_status, request_type, conversation_key)
            values ({':id, ' if item_id else ''}:src, :s, :sender, :b, cast(:p as jsonb), 'Synced', :t, :k)
            returning id
        """), {"id": item_id, "src": source, "s": subject, "sender": sender, "b": body,
               "p": json.dumps(parsed, default=str), "t": request_type,
               "k": f"EI-WEB-{uuid4().hex[:8]}"}).scalar_one())


def state(client, headers, item, **params):
    response = client.get(f"/api/v1/work-items/{item}/customer-confirmation", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def confirm(client, headers, item, customer):
    return client.post(f"/api/v1/work-items/{item}/confirm-customer", headers=headers,
                       json=protected_confirmation(item, customer))


def customer_ids(engine):
    with engine.connect() as conn:
        return {r.company_name: str(r.id) for r in conn.execute(text("select id, company_name from customers"))}


def test_weak_sender_customer_needs_confirmation_and_every_offered_candidate_is_accepted(env):
    engine, client, headers = env
    item = intake(engine, "Please book one 40HC.\nBooking Number: EIW-100\n")
    ids = customer_ids(engine)

    shown = state(client, headers["dispatcher"], item)
    assert shown["work_item_id"] == str(item)
    assert (shown["state"], shown["reason"], shown["evidence_status"]) == ("needs_confirmation", "customer_unconfirmed", "weak")
    assert shown["authorized_customer_id"] is None and shown["can_confirm"] is True
    assert shown["candidates"][0] == {"customer_id": ids["Example"], "company_name": "Example",
                                      "suggested": True, "selectable": True}
    assert {c["company_name"] for c in shown["candidates"]} == set(CUSTOMERS)
    assert all(isinstance(c["customer_id"], str) for c in shown["candidates"])
    detail = client.get(f"/api/v1/work-items/{item}", headers=headers["dispatcher"]).json()
    assert "create_load" in detail["allowed_actions"]  # offered; the command refuses it until confirmed

    chosen = next(c for c in shown["candidates"] if c["company_name"] == "Gulf Coast Retail Distribution")
    result = confirm(client, headers["dispatcher"], item, chosen["company_name"])
    assert result.status_code == 200, result.text
    after = state(client, headers["dispatcher"], item)
    assert (after["state"], after["reason"]) == ("confirmed", "server_confirmation")
    assert after["authorized_customer_id"] == chosen["customer_id"]
    assert after["authorized_customer"] == "Gulf Coast Retail Distribution"
    recorded = after["latest_confirmation"]
    assert recorded["confirmation_id"] == result.json()["confirmation_id"]
    assert recorded["customer_id"] == chosen["customer_id"] and recorded["current"] is True

    # Echoing the parsed sender-derived Customer contradicts the confirmation
    # and is refused; the Web client sends the authorized customer instead.
    before = snapshot(engine)
    echoed = client.post(f"/api/v1/work-items/{item}/create-load", headers=headers["dispatcher"],
                         json={"approved_fields": detail["parsed_data"]})
    assert echoed.status_code == 409 and "customer_mismatch" in echoed.json()["error"]["message"]
    assert snapshot(engine) == before
    # The confirmation authorizes the command it gated: one load, for that customer.
    created = client.post(f"/api/v1/work-items/{item}/create-load", headers=headers["dispatcher"],
                          json={"approved_fields": {**detail["parsed_data"], "Customer": after["authorized_customer"]}})
    assert created.status_code == 200, created.text
    with engine.connect() as conn:
        assert conn.execute(text("select customer from loads where source_intake_id = :i"),
                            {"i": item}).scalars().all() == ["Gulf Coast Retail Distribution"]


def test_missing_customer_evidence_offers_all_records_with_no_suggestion(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIW-101\n", sender="")
    shown = state(client, headers["dispatcher"], item)
    assert (shown["state"], shown["evidence_status"], shown["evidence_customer"]) == ("needs_confirmation", "none", "")
    assert not any(c["suggested"] for c in shown["candidates"])
    assert {c["company_name"] for c in shown["candidates"]} == set(CUSTOMERS)
    narrowed = state(client, headers["dispatcher"], item, search="shipper")
    assert [c["company_name"] for c in narrowed["candidates"]] == ["Another Shipper LLC"]


def test_verified_label_needs_no_confirmation_and_another_customer_is_ineligible(env):
    engine, client, headers = env
    item = intake(engine, "Customer: Another Shipper LLC\nBooking Number: EIW-102\n")
    ids = customer_ids(engine)
    shown = state(client, headers["dispatcher"], item)
    assert (shown["state"], shown["reason"], shown["evidence_status"]) == ("verified", "verified_label", "verified")
    assert shown["authorized_customer_id"] == ids["Another Shipper LLC"]
    assert shown["candidates"] == [] and shown["can_confirm"] is False

    before = snapshot(engine)
    refused = confirm(client, headers["dispatcher"], item, "Example")
    assert refused.status_code == 409 and "customer_evidence_mismatch" in refused.json()["error"]["message"]
    assert snapshot(engine) == before


def test_unverified_label_limits_candidates_and_refuses_any_other_customer(env):
    engine, client, headers = env
    # A historical record: the label's original spelling was not kept.
    item = intake(engine, "Customer: Another Shipper LLC\nBooking Number: EIW-113\n", provenance=False)
    ids = customer_ids(engine)
    shown = state(client, headers["dispatcher"], item)
    assert (shown["state"], shown["reason"]) == ("needs_confirmation", "customer_provenance_unverified")
    assert [(c["customer_id"], c["suggested"]) for c in shown["candidates"]] == [(ids["Another Shipper LLC"], True)]

    before = snapshot(engine)
    refused = confirm(client, headers["dispatcher"], item, "Example")  # not offered
    assert refused.status_code == 409 and "customer_evidence_mismatch" in refused.json()["error"]["message"]
    assert snapshot(engine) == before
    assert confirm(client, headers["dispatcher"], item, "Another Shipper LLC").status_code == 200
    assert state(client, headers["dispatcher"], item)["state"] == "confirmed"


def test_unknown_customer_is_refused_without_writes(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIW-103\n")
    before = snapshot(engine)
    refused = client.post(f"/api/v1/work-items/{item}/confirm-customer", headers=headers["dispatcher"],
                          json=protected_confirmation(item, "Not A Customer Inc", customer_id=9223372036854775807))
    assert refused.status_code == 409 and "customer_not_found" in refused.json()["error"]["message"]
    assert snapshot(engine) == before


def test_role_without_work_item_access_can_neither_read_nor_confirm(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIW-104\n")
    assert client.get(f"/api/v1/work-items/{item}/customer-confirmation", headers=headers["accounting"]).status_code == 403
    before = snapshot(engine)
    assert confirm(client, headers["accounting"], item, "Example").status_code == 403
    assert client.get(f"/api/v1/work-items/{item}/customer-confirmation").status_code == 401
    assert snapshot(engine) == before
    assert state(client, headers["manager"], item)["can_confirm"] is True


def test_conflicting_labels_block_with_no_candidates(env):
    engine, client, headers = env
    item = intake(engine, "Customer: Example\nCustomer: Another Shipper LLC\nBooking Number: EIW-105\n")
    shown = state(client, headers["dispatcher"], item)
    assert (shown["state"], shown["reason"], shown["evidence_status"]) == ("blocked", "conflicting_customer", "conflicting")
    assert shown["candidates"] == [] and shown["can_confirm"] is False
    before = snapshot(engine)
    refused = confirm(client, headers["dispatcher"], item, "Example")
    assert refused.status_code == 409 and "conflicting_customer" in refused.json()["error"]["message"]
    assert snapshot(engine) == before


def test_ambiguous_label_blocks_and_ambiguous_names_are_not_selectable(env):
    engine, client, headers = env
    with engine.begin() as conn:  # same identity key, different company_name
        conn.execute(text("insert into customers (company_name) values ('Twin Freight'), ('TWIN  FREIGHT')"))
    blocked = intake(engine, "Customer: Twin Freight\nBooking Number: EIW-106\n")
    shown = state(client, headers["dispatcher"], blocked)
    assert (shown["state"], shown["reason"]) == ("blocked", "customer_ambiguous")

    weak = intake(engine, "Booking Number: EIW-107\n")
    twins = [c for c in state(client, headers["dispatcher"], weak)["candidates"] if "twin" in c["company_name"].lower()]
    assert len(twins) == 2 and not any(c["selectable"] for c in twins)
    before = snapshot(engine)
    refused = confirm(client, headers["dispatcher"], weak, twins[0]["company_name"])
    assert refused.status_code == 409 and "customer_ambiguous" in refused.json()["error"]["message"]
    assert snapshot(engine) == before


def test_changed_evidence_makes_the_confirmation_stale_until_confirmed_again(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIW-108\n")
    assert confirm(client, headers["dispatcher"], item, "Example").status_code == 200
    with engine.begin() as conn:
        conn.execute(text("update order_intake set raw_text = raw_text || 'Updated note.' where id = :i"), {"i": item})

    stale = state(client, headers["dispatcher"], item)
    assert (stale["state"], stale["reason"]) == ("stale", "customer_confirmation_stale")
    assert stale["authorized_customer_id"] is None and stale["can_confirm"] is True
    assert stale["latest_confirmation"]["customer"] == "Example" and stale["latest_confirmation"]["current"] is False
    assert stale["candidates"]

    assert confirm(client, headers["dispatcher"], item, "Example").status_code == 200
    assert state(client, headers["dispatcher"], item)["state"] == "confirmed"


def test_adjacent_bigint_identifiers_stay_exact(env):
    engine, client, headers = env
    with engine.begin() as conn:
        conn.execute(text("insert into customers (id, company_name) values (:a, 'Adjacent Alpha'), (:b, 'Adjacent Beta')"),
                     {"a": ADJ_A, "b": ADJ_B})
    first = intake(engine, "Booking Number: EIW-109\n", item_id=ADJ_ITEM_1)
    second = intake(engine, "Booking Number: EIW-110\n", item_id=ADJ_ITEM_2)

    candidates = {c["company_name"]: c["customer_id"] for c in state(client, headers["dispatcher"], first)["candidates"]}
    assert (candidates["Adjacent Alpha"], candidates["Adjacent Beta"]) == (str(ADJ_A), str(ADJ_B))
    result = confirm(client, headers["dispatcher"], str(ADJ_ITEM_1), "Adjacent Beta")
    assert result.status_code == 200 and result.json()["work_item_id"] == str(ADJ_ITEM_1)

    confirmed = state(client, headers["dispatcher"], str(ADJ_ITEM_1))
    assert confirmed["work_item_id"] == str(ADJ_ITEM_1)
    assert confirmed["authorized_customer_id"] == str(ADJ_B)
    assert confirmed["latest_confirmation"]["customer_id"] == str(ADJ_B)
    untouched = state(client, headers["dispatcher"], str(ADJ_ITEM_2))
    assert (untouched["work_item_id"], untouched["state"]) == (str(ADJ_ITEM_2), "needs_confirmation")
    assert untouched["latest_confirmation"] is None
    assert second == ADJ_ITEM_2


def test_non_email_item_is_not_applicable(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIW-111\n", source="manual_entry")
    shown = state(client, headers["dispatcher"], item)
    assert (shown["applicable"], shown["state"], shown["candidates"], shown["can_confirm"]) == (False, "not_applicable", [], False)


def test_lookup_outage_fails_closed(env, monkeypatch):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIW-112\n")
    from repositories import customer_confirmation_repo

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("customer master unavailable")

    monkeypatch.setattr(customer_confirmation_repo, "list_confirmation_candidates", unavailable)
    shown = state(client, headers["dispatcher"], item)
    assert (shown["state"], shown["reason"], shown["candidates"], shown["can_confirm"]) == ("blocked", "lookup_unavailable", [], False)


def test_unknown_work_item_is_not_found(env):
    _engine, client, headers = env
    response = client.get("/api/v1/work-items/9223372036854775807/customer-confirmation", headers=headers["dispatcher"])
    assert response.status_code == 404
