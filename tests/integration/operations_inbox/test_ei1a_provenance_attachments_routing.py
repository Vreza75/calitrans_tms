"""EI-1A review round 2 (reviewed HEAD 5e1c683): F1 raw customer provenance,
F2 MIME attachment customer conflicts, F4 actionable routing.

Genuine MIME ingestion (tests/integration/operations_inbox/mime_ingest.py):
production email_client fetches and decodes each RFC 822 message - body and
attachments - and the unchanged sync engine ingests it. Disposable
PostgreSQL, synthetic records. Every refused command is checked against
complete snapshots (Env.snapshot: full rows of loads, status_events,
order_intake, drafts, documents, communications, domain_events,
dispatcher_actions, customers, app_users).

One shared decision is exercised everywhere: the evidence pool (email labels
with provenance, attachment claims) -> resolve_customer_authority ->
email_load_action_state, used by the command guard, Inbox routing and the
detail API's allowed_actions alike.
"""
import json
import os

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox.mime_ingest import ingest_mime
from tests.integration.operations_inbox.test_ei1a_customer_identity import _booking, env  # noqa: F401
from tests.integration.operations_inbox.harness import protected_confirmation

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

B = "Harbor Logistics"


def _update(env, intake, load):
    return env.post(intake, "update-load", {"load_id": load, "approved_fields": {"Warehouse": "Provenance Dock"}})


def _refused(env, call, reason):
    before = env.snapshot()
    response = call()
    assert response.status_code == 409, response.text
    assert reason in response.json()["error"]["message"], response.text
    assert env.snapshot() == before


def _state(env, intake):
    with env.engine.connect() as conn:
        matched, queue, parsed = conn.execute(text(
            "select matched_load_id, work_queue, parsed_data from order_intake where id = :i"), {"i": intake}).one()
    actions = env.client.get(f"/api/v1/work-items/{intake}", headers=env.headers["dispatcher"]).json()["allowed_actions"]
    return matched, queue, parsed, actions


def _email(booking, label=None, extra=""):
    customer = f"Customer: {label}\n" if label else ""
    return f"Please update the delivery.\n{customer}Booking Number: {booking}\n{extra}"


# --- F1: raw customer provenance -------------------------------------------

# Each identity-changing character, and the customer-master record the
# normalized text would name instead.
UNICODE_PAIRS = {
    "U+200B zero width space": ("Harbor​Logistics", "HarborLogistics"),
    "U+00A0 no-break space": ("Harbor Logistics", "Harbor Logistics"),
    "U+2007 figure space": ("Harbor Logistics", "Harbor Logistics"),
    "U+202F narrow no-break space": ("Harbor Logistics", "Harbor Logistics"),
    "U+2013 en dash": ("Harbor–Logistics", "Harbor-Logistics"),
}


@pytest.mark.parametrize("name", sorted(UNICODE_PAIRS))
def test_f1_identity_changing_character_keeps_its_own_customer(env, name):
    a, b = UNICODE_PAIRS[name]
    env.customer(a)
    env.customer(b)
    booking_b, booking_a = _booking(), _booking()
    load_b = env.load(booking_b, b)
    load_a = env.load(booking_a, a, "TGHU8765432")

    intake = ingest_mime(env.engine, _email(booking_b, a))
    matched, queue, parsed, actions = _state(env, intake)
    assert [c["raw_value"] for c in parsed["_customer_raw_evidence"]] == [a]  # original spelling kept
    assert (matched, queue) == (None, "Review") and "update_existing_load" not in actions
    _refused(env, lambda: _update(env, intake, load_b), "customer_mismatch")

    own = ingest_mime(env.engine, _email(booking_a, a, "Container Number: TGHU8765432\n"))
    matched, _, _, actions = _state(env, own)
    assert matched == load_a and "update_existing_load" in actions
    assert _update(env, own, load_a).status_code == 200


def test_f1_typographic_zero_width_space_still_matches_when_only_one_record_exists(env):
    """The certified fallback: a raw spelling naming no master record falls
    back to its normalized spelling."""
    env.customer("HarborLogistics")
    booking = _booking()
    load = env.load(booking, "HarborLogistics")
    intake = ingest_mime(env.engine, _email(booking, "Harbor​Logistics"))
    assert _update(env, intake, load).status_code == 200


def test_f1_lost_raw_spelling_never_authorizes(env, monkeypatch):
    from services import email_parser

    a, b = UNICODE_PAIRS["U+200B zero width space"]
    env.customer(a)
    env.customer(b)
    booking = _booking()
    load_b = env.load(booking, b)
    monkeypatch.setattr(email_parser, "latest_message_raw_text", lambda body: None)
    intake = ingest_mime(env.engine, _email(booking, a))
    _, _, parsed, actions = _state(env, intake)
    assert parsed.get("_customer_raw_evidence_unavailable") is True and "_customer_raw_evidence" not in parsed
    assert "update_existing_load" not in actions
    # The weak labels still limit confirmation to the records they could be.
    _refused(env, lambda: _update(env, intake, load_b), "customer_provenance_unverified")


def _historical(env, label, load):
    """A record ingested before raw provenance existed: only normalized text
    and normalized parser output were persisted."""
    from services.email_parser import parse_email_text

    body = _email(_load_booking(env, load), label)
    parsed = parse_email_text("Historical update", body, "dispatch@shipper.example")
    with env.engine.begin() as conn:
        return conn.execute(text("""
            insert into order_intake (source, source_subject, source_sender, raw_text, parsed_data, intake_status,
                                      review_status, request_type, matched_load_id, work_queue)
            values ('operations_email', 'Historical update', 'dispatch@shipper.example', :b, cast(:p as jsonb),
                    'Synced', 'Open', 'Booking Update', :l, 'Existing Loads') returning id
        """), {"b": body, "p": json.dumps(parsed, default=str), "l": load}).scalar_one()


def _load_booking(env, load):
    with env.engine.connect() as conn:
        return conn.execute(text("select booking_number from loads where id = :i"), {"i": load}).scalar_one()


def test_f1_ambiguous_historical_record_requires_renewed_confirmation(env):
    """Normalized "Harbor Logistics" could have been the NBSP customer or the
    regular-space one: no silent authority. Confirmation is limited to those
    two records, and then the action is offered and allowed."""
    env.customer("Harbor Logistics")
    b_id = env.customer(B)
    env.customer("Globex Freight")
    load_b = env.load(_booking(), B)
    intake = _historical(env, B, load_b)

    _, _, _, actions = _state(env, intake)
    assert "update_existing_load" not in actions
    _refused(env, lambda: _update(env, intake, load_b), "customer_provenance_unverified")
    _refused(env, lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, "Globex Freight")),
             "customer_evidence_mismatch")

    confirmed = env.post(intake, "confirm-customer", protected_confirmation(intake, B))
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["work_item_id"] == str(intake) and int(confirmed.json()["confirmation_id"]) > 0
    _, _, _, actions = _state(env, intake)
    assert "update_existing_load" in actions
    assert _update(env, intake, load_b).status_code == 200
    with env.engine.connect() as conn:
        assert conn.execute(text("select count(*) from customers where id = :i"), {"i": b_id}).scalar_one() == 1


def test_f1_historical_record_with_one_possible_customer_needs_confirmation(env):
    """Superseded in review round 4: one matching customer-master record
    today proves nothing about the original spelling (a rename, addition or
    deletion changes the count), so a historical label never authorizes on
    its own. After confirmation the workflow continues."""
    env.customer(B)
    load_b = env.load(_booking(), B)
    intake = _historical(env, B, load_b)
    _, _, _, actions = _state(env, intake)
    assert "update_existing_load" not in actions
    _refused(env, lambda: _update(env, intake, load_b), "customer_provenance_unverified")
    assert env.post(intake, "confirm-customer", protected_confirmation(intake, B)).status_code == 200
    _, _, _, actions = _state(env, intake)
    assert "update_existing_load" in actions
    assert _update(env, intake, load_b).status_code == 200


# --- F2: MIME attachment customer conflicts --------------------------------

def _attachment(customer, booking):
    body = f"DELIVERY ORDER\nCustomer: {customer}\nBooking Number: {booking}\nWarehouse: Document Dock\n"
    return [("delivery_order.txt", body.encode("utf-8"), "text/plain")]


@pytest.mark.parametrize("document_customer", ["Harbor Logistics", "Globex Freight"],
                         ids=["attachment-names-NBSP-customer", "attachment-names-other-customer"])
def test_f2_attachment_naming_another_customer_fails_closed(env, document_customer):
    for name in ("Harbor Logistics", B, "Globex Freight"):
        env.customer(name)
    booking = _booking()
    load_b = env.load(booking, B)
    intake = ingest_mime(env.engine, _email(booking, B), attachments=_attachment(document_customer, booking))
    matched, queue, parsed, actions = _state(env, intake)

    claims = [c for a in parsed["_operations_attachments"] for c in a["parsed_data"]["_field_candidates"]
              if c["field"] == "Customer"]
    assert claims and claims[0]["source"] == "document"  # persisted with its source
    assert (matched, queue) == (None, "Review")
    assert "update_existing_load" not in actions and "create_load" not in actions
    _refused(env, lambda: _update(env, intake, load_b), "conflicting_customer")
    _refused(env, lambda: env.post(intake, "link-load", {"load_id": load_b}), "conflicting_customer")


def test_f2_attachment_naming_the_same_customer_is_a_valid_workflow(env):
    env.customer("Harbor Logistics")
    env.customer(B)
    booking = _booking()
    load_b = env.load(booking, B)
    intake = ingest_mime(env.engine, _email(booking, B), attachments=_attachment(B, booking))
    matched, _, _, actions = _state(env, intake)
    assert matched == load_b and "update_existing_load" in actions
    assert _update(env, intake, load_b).status_code == 200


def test_f2_document_label_alone_is_trustworthy_customer_evidence(env):
    """An email without its own customer label, with an attachment naming
    the customer: the document claim participates and authorizes."""
    env.customer(B)
    booking = _booking()
    load_b = env.load(booking, B)
    intake = ingest_mime(env.engine, _email(booking), attachments=_attachment(B, booking))
    _, _, _, actions = _state(env, intake)
    assert "update_existing_load" in actions
    assert _update(env, intake, load_b).status_code == 200


# --- F4: actionable routing -------------------------------------------------

def test_f4_unconfirmed_customer_offers_no_update_until_a_dispatcher_confirms(env):
    env.customer(B)
    booking = _booking()
    load_b = env.load(booking, B)
    intake = ingest_mime(env.engine, _email(booking, extra="Container Number: MSCU1234567\n"))
    matched, _, _, actions = _state(env, intake)
    assert matched == load_b  # review hint kept for the dispatcher
    assert "update_existing_load" not in actions
    _refused(env, lambda: _update(env, intake, load_b), "customer_unconfirmed")

    assert env.post(intake, "confirm-customer", protected_confirmation(intake, B)).status_code == 200
    _, _, _, actions = _state(env, intake)
    assert "update_existing_load" in actions
    assert _update(env, intake, load_b).status_code == 200


def test_f4_routed_load_owned_by_another_customer_is_not_actionable(env):
    """The label resolves (to Acme) but the booking names Harbor's load:
    routing drops the match; the action is not offered; the guard refuses."""
    env.customer("Acme Freight")
    env.customer(B)
    booking = _booking()
    load_b = env.load(booking, B)
    intake = ingest_mime(env.engine, _email(booking, "Acme Freight"))
    matched, _, _, actions = _state(env, intake)
    assert matched is None and "update_existing_load" not in actions
    _refused(env, lambda: _update(env, intake, load_b), "customer_mismatch")
