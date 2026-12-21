"""Raw email customer evidence versus customer-master identity (PR #29).

Emails go through the real ingestion path (RFC 822 -> harness decoder ->
sync_operations_email_engine: triage, parsing, classification, persistence);
mutations go through real FastAPI routes and the child-approval command
against a UTF-8 / en_US.UTF-8 disposable PostgreSQL database.

The canonical field extractor's ``_clean`` maps U+00A0 to a space and
collapses Python ``\\s`` (which includes the no-break spaces U+2007 and
U+202F), so the label actually written in the email - and naming customer A
exactly - was replaced by customer B's name before any identity decision.
Every rejection asserts an unchanged whole-table snapshot.
"""
from email.message import EmailMessage
import os
import unicodedata
from unittest import mock
from uuid import uuid4

import pytest
from sqlalchemy import text

from application.exceptions import ConflictError
from tests.integration.operations_inbox.harness import _decode_email_file
from tests.integration.operations_inbox.test_ei1a_customer_identity import (  # noqa: F401 (fixture)
    SENDER,
    Env,
    _booking,
    _draft,
    env,
)
from tests.integration.operations_inbox.harness import protected_confirmation

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

SPACE_B = "Harbor Logistics"
NO_BREAK = {"NBSP": " ", "FIGURE SPACE": " ", "NARROW NBSP": " "}


_LETTERS = str.maketrans("0123456789", "ghijklmnop")


def ingest(env, tmp_path, body, *, subject=None, require_raw_evidence=True):
    """One real inbound email through the sync engine; returns the intake id."""
    from services import email_client, operations_inbox_service

    # Letters-only unique token: a mixed hex token can be read as a
    # reference number, which would add an identifier the fixture loads lack.
    subject = subject or f"Booking request {uuid4().hex[:8].translate(_LETTERS)}"
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, SENDER, "dispatch@calitranscorp.com"
    msg["Message-ID"] = f"<{uuid4().hex}@example.invalid>"
    msg["Date"] = "Thu, 10 Dec 2026 08:00:00 -0600"
    msg.set_content(body, charset="utf-8")
    path = tmp_path / f"{uuid4().hex}.eml"
    path.write_bytes(bytes(msg))
    message = _decode_email_file(path)
    assert body.strip() in message["body"]  # the exact characters survived decoding
    message.update({"direction": "inbound", "mailbox": "dispatch@calitranscorp.com:INBOX",
                    "mailbox_account": "dispatch@calitranscorp.com", "id": message["message_id"]})
    with mock.patch.object(email_client, "fetch_operations_email_sync", lambda limit=12, time_budget_seconds=None: [message]):
        operations_inbox_service.sync_operations_email_engine(limit=5, time_budget_seconds=30)
    with env.engine.connect() as conn:
        intake, parsed = conn.execute(text("select id, parsed_data from order_intake where source_subject=:s"),
                                      {"s": subject}).one()
    # raw_text is the normalized classification text; the email's original
    # customer-label spellings are kept separately for identity decisions.
    if require_raw_evidence:
        labels = [line.split(":", 1)[1].strip() for line in body.splitlines() if line.startswith("Customer:")]
        stored = [c["raw_value"] for c in parsed.get("_customer_raw_evidence") or []]
        assert all(label in stored for label in labels), (labels, stored)
    return intake


OTHER_CONTAINER = "TGHU8765432"  # distinct container so only the customer decides


def update_body(booking, *labels, container="MSCU1234567"):
    lines = "".join(f"Customer: {label}\n" for label in labels)
    return f"Please update the delivery.\n{lines}Booking Number: {booking}\nContainer Number: {container}\n"


def _update(env, intake, load):
    return env.post(intake, "update-load", {"load_id": load, "approved_fields": {"Warehouse": "Raw Dock"}})


# --- Whitespace the extractor collapses but PostgreSQL keeps distinct ---

@pytest.mark.parametrize("name", list(NO_BREAK))
def test_no_break_space_label_cannot_authorize_the_regular_space_customer(env, tmp_path, name):
    label_a = f"Harbor{NO_BREAK[name]}Logistics"
    env.customer(label_a)
    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    load_a = env.load(_booking(), label_a, OTHER_CONTAINER)
    intake = ingest(env, tmp_path, update_body(booking, label_a))
    env.blocked(lambda: _update(env, intake, load_b), 409, "customer_mismatch")

    own = ingest(env, tmp_path, update_body(env_booking(env, load_a), label_a, container=OTHER_CONTAINER))
    response = _update(env, own, load_a)
    assert response.status_code == 200, response.text


def env_booking(env, load):
    with env.engine.connect() as conn:
        return conn.execute(text("select booking_number from loads where id=:i"), {"i": load}).scalar_one()


@pytest.mark.parametrize("name", list(NO_BREAK))
def test_no_break_space_label_creates_a_load_for_its_own_master_customer(env, tmp_path, name):
    label_a = f"Harbor{NO_BREAK[name]}Logistics"
    env.customer(label_a)
    env.customer(SPACE_B)
    booking = _booking()
    intake = ingest(env, tmp_path, f"New booking.\nCustomer: {label_a}\nBooking Number: {booking}\n",
                    subject=f"New Booking {booking}")
    created = env.post(intake, "create-load", {"approved_fields": {"Booking Number": booking, "TYPE": "Import"}})
    assert created.status_code == 200, created.text
    with env.engine.connect() as conn:
        assert conn.execute(text("select customer from loads where id=:i"),
                            {"i": created.json()["load_id"]}).scalar_one() == label_a


def test_customer_master_lookup_outage_fails_closed(env, tmp_path, monkeypatch):
    """Resolving a label against the customer master is part of the
    authority decision: an outage there blocks the action (no 500, no write)."""
    from repositories import customer_confirmation_repo

    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    update = ingest(env, tmp_path, update_body(booking, SPACE_B))
    new_booking = _booking()
    create = ingest(env, tmp_path, f"New booking.\nCustomer: {SPACE_B}\nBooking Number: {new_booking}\n")

    def unavailable(*args, **kwargs):
        raise RuntimeError("synthetic customer-master outage")

    monkeypatch.setattr(customer_confirmation_repo, "find_customer_matches", unavailable)
    env.blocked(lambda: _update(env, update, load_b), 409, "lookup_unavailable")
    env.blocked(lambda: env.post(create, "create-load", {"approved_fields": {"Booking Number": new_booking, "TYPE": "Import"}}),
                409, "lookup_unavailable")


def test_typographic_nbsp_still_matches_when_only_the_regular_space_customer_exists(env, tmp_path):
    """Legitimate HTML/typographic NBSP: no master record has the raw
    spelling, so the label resolves to the single regular-space record."""
    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    intake = ingest(env, tmp_path, update_body(booking, "Harbor Logistics"))
    assert _update(env, intake, load_b).status_code == 200


def test_collapsible_unicode_spaces_are_one_identity_in_postgresql(env, tmp_path):
    """EM SPACE is whitespace to both engines: same identity, no swap."""
    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    intake = ingest(env, tmp_path, update_body(booking, "Harbor Logistics"))
    assert _update(env, intake, load_b).status_code == 200


# --- Case, accents, compatibility characters ---

@pytest.mark.parametrize("master, label, allowed", [
    ("Harbor Logistics", "HARBOR   logistics", True),                                 # ASCII case + spaces
    ("Ölwerk Transport", "ölwerk transport", False),                                  # non-ASCII case
    ("Ölwerk Transport", "ÖLWERK TRANSPORT", True),                                   # only ASCII case differs
    (unicodedata.normalize("NFC", "Café Société"), unicodedata.normalize("NFD", "Café Société"), True),
    ("Café Société", "Cafe Societe", False),                                         # accents dropped
    ("fine Freight", "ﬁne Freight", False),                                          # compatibility ligature
    ("ﬁne Freight", "ﬁne Freight", True),
])
def test_label_identity_controls(env, tmp_path, master, label, allowed):
    env.customer(master)
    booking = _booking()
    load = env.load(booking, master)
    intake = ingest(env, tmp_path, update_body(booking, label))
    if allowed:
        assert _update(env, intake, load).status_code == 200
    else:
        env.blocked(lambda: _update(env, intake, load), 409)


# --- Contradictory labels ---

def test_nbsp_and_regular_space_labels_conflict_when_both_are_master_customers(env, tmp_path):
    env.customer("Harbor Logistics")
    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    intake = ingest(env, tmp_path, update_body(booking, "Harbor Logistics", SPACE_B))
    env.blocked(lambda: _update(env, intake, load_b), 409, "conflicting_customer")
    env.blocked(lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, SPACE_B)), 409, "conflicting_customer")


def test_nbsp_and_regular_space_labels_agree_when_they_resolve_to_one_master_customer(env, tmp_path):
    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    intake = ingest(env, tmp_path, update_body(booking, "Harbor Logistics", SPACE_B))
    assert _update(env, intake, load_b).status_code == 200


# --- Child approval from an ingested email ---

def test_child_approval_uses_the_raw_label_identity(env, tmp_path):
    from application.work_items.movement_commands import approve_container_movements

    label_a = "Harbor Logistics"
    env.customer(label_a)
    env.customer(SPACE_B)
    actor = env.actors["dispatcher"]

    for draft_customer, allowed in ((SPACE_B, False), (label_a, True)):
        booking = _booking()
        intake = ingest(env, tmp_path, f"New booking for 2 containers.\nCustomer: {label_a}\nBooking Number: {booking}\n",
                        subject=f"New Booking {booking}")
        with env.engine.begin() as conn:
            conn.execute(text("update order_intake set conversation_key=:b where id=:i"), {"b": booking, "i": intake})
            conn.execute(text("delete from order_intake_drafts where conversation_key=:b"), {"b": booking})
        _draft(env, intake, booking, draft_customer)
        if not allowed:
            before = env.snapshot()
            with pytest.raises(ConflictError):
                approve_container_movements(actor=actor, intake_id=intake, conversation_key=booking, expected_quantity=2)
            assert env.snapshot() == before
            continue
        approve_container_movements(actor=actor, intake_id=intake, conversation_key=booking, expected_quantity=2)
        with env.engine.connect() as conn:
            assert conn.execute(text("select customer from loads where source_intake_id=:i order by id"),
                                {"i": intake}).scalars().all() == [label_a, label_a]
