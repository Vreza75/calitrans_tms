"""Load customer-ownership identity at the mutation boundary (PR #29 P2).

Customer A's master name contains a nonbreaking space, customer B's a
regular space. Python ``str.split()`` treats U+00A0 as whitespace while
PostgreSQL's ``[[:space:]]`` (glibc en_US.UTF-8) does not, so the Python
key made A and B interchangeable when scoping the target load: confirming A
authorized updating B's load. Ownership of the target load must be the
customer-master ID, resolved in PostgreSQL. Every rejection asserts an
unchanged whole-table snapshot (loads, audits, communications, intakes,
drafts, confirmations, customers, accounts).
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
import unicodedata

import pytest
from sqlalchemy import event, text

from application.exceptions import ConflictError
from tests.integration.operations_inbox.test_ei1a_customer_identity import (  # noqa: F401 (fixture)
    Env,
    _booking,
    _draft,
    _weak_update,
    env,
)
from tests.integration.operations_inbox.harness import protected_confirmation, protected_confirmation_kwargs

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

NBSP_A = "Harbor Logistics"   # customer A: nonbreaking space
SPACE_B = "Harbor Logistics"       # customer B: regular space
RESOLVER_SQL = "from loads where upper(btrim(booking_number))"


def _confirmed_update(env, confirm, load_customer, *, fields=None, route="update-load"):
    """Confirm `confirm` on a weak intake, create a load owned by
    `load_customer` for the same booking, return (intake, load, response)."""
    booking = _booking()
    load = env.load(booking, load_customer)
    intake = env.intake(_weak_update(booking))
    confirmed = env.post(intake, "confirm-customer", protected_confirmation(intake, confirm))
    assert confirmed.status_code == 200, confirmed.text
    return intake, load, booking


def _update(env, intake, load, fields=None):
    return env.post(intake, "update-load", {"load_id": load, "approved_fields": fields or {"Warehouse": "Owner Dock"}})


def _warehouse(env, load):
    with env.engine.connect() as conn:
        return conn.execute(text("select warehouse from loads where id=:i"), {"i": load}).scalar_one()


# --- The reported defect and its siblings: distinct master IDs ---

@pytest.mark.parametrize("confirm, other", [
    (NBSP_A, SPACE_B), (SPACE_B, NBSP_A),
    ("Straße Logistics", "Strasse Logistics"),
    ("Acme Freight", "Acme Freight Inc"),
])
def test_confirmed_customer_cannot_update_another_master_customers_load(env, confirm, other):
    assert env.customer(confirm) != env.customer(other)
    intake, load, _ = _confirmed_update(env, confirm, other)
    env.blocked(lambda: _update(env, intake, load), 409, "customer_mismatch")          # client Customer omitted
    env.blocked(lambda: _update(env, intake, load, {"Customer": other, "Warehouse": "X"}), 409, "customer_mismatch")
    env.blocked(lambda: env.post(intake, "link-load", {"load_id": load}), 409, "customer_mismatch")
    assert _warehouse(env, load) is None


@pytest.mark.parametrize("confirm, other", [(NBSP_A, SPACE_B), ("Straße Logistics", "Strasse Logistics")])
def test_same_master_id_update_succeeds_and_keeps_the_canonical_name(env, confirm, other):
    env.customer(confirm)
    env.customer(other)
    intake, load, _ = _confirmed_update(env, confirm, confirm)
    response = _update(env, intake, load)
    assert response.status_code == 200, response.text
    with env.engine.connect() as conn:
        assert conn.execute(text("select warehouse, customer from loads where id=:i"),
                            {"i": load}).one() == ("Owner Dock", confirm)
    assert _update(env, intake, load, {"Customer": confirm, "Warehouse": "Owner Dock"}).status_code == 200


def test_canonically_equivalent_load_customer_resolves_to_the_same_id(env):
    composed = unicodedata.normalize("NFC", "Café Société")
    env.customer(composed)
    intake, load, _ = _confirmed_update(env, composed, unicodedata.normalize("NFD", composed))
    assert _update(env, intake, load).status_code == 200


def test_unaccented_lookalike_load_customer_is_not_the_confirmed_customer(env):
    env.customer("Café Société")
    env.customer("Cafe Societe")
    intake, load, _ = _confirmed_update(env, "Café Société", "Cafe Societe")
    env.blocked(lambda: _update(env, intake, load), 409, "customer_mismatch")


# --- Legacy load ownership resolution ---

def test_ambiguous_legacy_load_ownership_is_rejected(env):
    env.customer("Delta Lines")
    intake, load, _ = _confirmed_update(env, "Delta Lines", "Delta Lines")
    env.customer("DELTA   LINES")  # a later duplicate identity makes the stored name ambiguous
    env.blocked(lambda: _update(env, intake, load), 409, "load_customer_ambiguous")


@pytest.mark.parametrize("load_customer", [None, "", "   ", "Unknown Carrier Co"])
def test_missing_or_unresolved_load_ownership_is_rejected(env, load_customer):
    env.customer("Gulf Coast Retail Distribution")
    booking = _booking()
    with env.engine.begin() as conn:
        load = conn.execute(text("""
            insert into loads (booking_number, container_number, customer, status)
            values (:b, 'MSCU1234567', :c, 'Booking Verified') returning id
        """), {"b": booking, "c": load_customer}).scalar_one()
    intake = env.intake(_weak_update(booking))
    assert env.post(intake, "confirm-customer", protected_confirmation(intake, "Gulf Coast Retail Distribution")).status_code == 200
    env.blocked(lambda: _update(env, intake, load), 409)


# --- Verified labels, conflicting labels, stale confirmations, outage ---

def _document_labeled_intake(env, booking, *names):
    """An intake with a persisted attachment, saved under the current
    customer-provenance contract, whose document-label customer candidates
    keep their raw values (document extraction keeps them as written; the
    email-body extractor canonicalizes NBSP to a space). Production stores
    document candidates only on the attachment (round 4)."""
    from services.load_matching_service import CUSTOMER_PROVENANCE_VERSION

    intake = env.intake(_weak_update(booking))
    candidates = [{"field": "Customer", "value": n, "source": "document", "method": "document_label", "valid": True}
                  for n in names]
    attachment = {"filename": "delivery_order.txt", "customer_provenance_version": CUSTOMER_PROVENANCE_VERSION,
                  "parsed_data": {"_field_candidates": candidates}}
    with env.engine.begin() as conn:
        conn.execute(text("""
            update order_intake set parsed_data = jsonb_set(parsed_data, '{_operations_attachments}',
                coalesce(parsed_data->'_operations_attachments', '[]'::jsonb) || cast(:c as jsonb)) where id=:i
        """), {"c": json.dumps([attachment]), "i": intake})
    return intake


def test_verified_nbsp_label_cannot_update_the_regular_space_customers_load(env):
    env.customer(NBSP_A)
    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    intake = _document_labeled_intake(env, booking, NBSP_A)
    env.blocked(lambda: _update(env, intake, load_b), 409, "customer_mismatch")


def test_verified_label_updates_its_own_master_customers_load(env):
    env.customer(NBSP_A)
    env.customer(SPACE_B)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    intake = _document_labeled_intake(env, booking, NBSP_A)
    assert _update(env, intake, load_a).status_code == 200


def test_nbsp_and_regular_space_labels_are_conflicting(env):
    """The Python evidence key merges these two labels; PostgreSQL, which
    decides at the mutation boundary, sees two customer identities."""
    env.customer(NBSP_A)
    env.customer(SPACE_B)
    booking = _booking()
    load = env.load(booking, NBSP_A)
    intake = _document_labeled_intake(env, booking, NBSP_A, SPACE_B)
    env.blocked(lambda: _update(env, intake, load), 409, "conflicting_customer")
    env.blocked(lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, NBSP_A)), 409, "conflicting_customer")


def test_historical_email_body_nbsp_label_needs_dispatcher_confirmation(env):
    """A record without ingestion-time raw evidence (historical): the email
    extractor reads the label only after normalization (U+00A0 -> space), so
    "Harbor Logistics" could have named either master record. It no longer
    silently denotes the regular-space customer (2026-12-11, F1): neither
    load is updatable until a dispatcher confirms the customer."""
    env.customer(NBSP_A)
    env.customer(SPACE_B)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    intake = env.intake(f"Customer: {NBSP_A}\n" + _weak_update(booking))
    env.blocked(lambda: _update(env, intake, load_a), 409, "customer_provenance_unverified")
    assert env.post(intake, "confirm-customer", protected_confirmation(intake, NBSP_A)).status_code == 200
    assert _update(env, intake, load_a).status_code == 200


def test_stale_confirmation_is_rejected_and_reconfirmation_restores_same_id_updates(env):
    env.customer(NBSP_A)
    env.customer(SPACE_B)
    intake, load, _ = _confirmed_update(env, NBSP_A, NBSP_A)
    with env.engine.begin() as conn:
        conn.execute(text("update order_intake set raw_text = raw_text || 'Please expedite.\n' where id=:i"),
                     {"i": intake})
    env.blocked(lambda: _update(env, intake, load), 409, "customer_confirmation_stale")
    assert env.post(intake, "confirm-customer", protected_confirmation(intake, NBSP_A)).status_code == 200
    assert _update(env, intake, load).status_code == 200


def test_lookup_outage_blocks_before_ownership(env):
    env.customer(NBSP_A)
    intake, load, _ = _confirmed_update(env, NBSP_A, NBSP_A)

    def fail(_conn, _cursor, statement, *_args):
        if RESOLVER_SQL in statement:
            raise RuntimeError("synthetic lookup outage")
    event.listen(env.engine, "before_cursor_execute", fail)
    try:
        env.blocked(lambda: _update(env, intake, load), 409, "lookup_unavailable")
    finally:
        event.remove(env.engine, "before_cursor_execute", fail)


def test_document_attachment_guard_rejects_the_other_customers_load(env):
    from application.work_items.email_matching import require_email_load_match
    from db_client import transaction

    env.customer(NBSP_A)
    env.customer(SPACE_B)
    intake, load, _ = _confirmed_update(env, NBSP_A, SPACE_B)

    def document_update():
        with transaction() as conn:
            require_email_load_match(conn, intake, approved_fields={"Warehouse": "Doc Dock"}, load_id=load)
    before = env.snapshot()
    with pytest.raises(ConflictError, match="customer_mismatch"):
        document_update()
    assert env.snapshot() == before


# --- Child approval, exact retry, concurrency ---

def test_child_approval_draft_with_the_other_space_variant_is_rejected_and_same_id_approves(env):
    from application.work_items.customer_confirmation import confirm_work_item_customer
    from application.work_items.movement_commands import approve_container_movements

    env.customer(NBSP_A)
    env.customer(SPACE_B)
    actor = env.actors["dispatcher"]
    lookups = []

    def spy(_conn, _cursor, statement, *_args):
        if RESOLVER_SQL in statement:
            lookups.append(statement)

    booking = _booking()
    intake = env.intake(f"New booking.\nBooking Number: {booking}\n", request_type="New Booking", booking=booking)
    _draft(env, intake, booking, SPACE_B)
    confirm_work_item_customer(intake, NBSP_A, actor=actor, **protected_confirmation_kwargs(intake, NBSP_A))
    before = env.snapshot()
    with pytest.raises(ConflictError, match="ownership evidence differs"):
        approve_container_movements(actor=actor, intake_id=intake, conversation_key=booking, expected_quantity=2)
    assert env.snapshot() == before

    booking = _booking()
    intake = env.intake(f"New booking.\nBooking Number: {booking}\n", request_type="New Booking", booking=booking)
    _draft(env, intake, booking, NBSP_A)
    confirm_work_item_customer(intake, NBSP_A, actor=actor, **protected_confirmation_kwargs(intake, NBSP_A))
    first = approve_container_movements(actor=actor, intake_id=intake, conversation_key=booking, expected_quantity=2)
    with env.engine.connect() as conn:
        assert conn.execute(text("select customer from loads where source_intake_id=:i order by id"),
                            {"i": intake}).scalars().all() == [NBSP_A, NBSP_A]
    before = env.snapshot()
    event.listen(env.engine, "before_cursor_execute", spy)
    try:
        retry = approve_container_movements(actor=actor, intake_id=intake, conversation_key=booking, expected_quantity=2)
    finally:
        event.remove(env.engine, "before_cursor_execute", spy)
    assert retry.load_ids_by_slot == first.load_ids_by_slot and retry.created_load_ids == ()
    assert env.snapshot() == before and lookups == []


def test_concurrent_cross_customer_updates_are_all_rejected_without_writes(env):
    env.customer(NBSP_A)
    env.customer(SPACE_B)
    intake, load, _ = _confirmed_update(env, NBSP_A, SPACE_B)
    before = env.snapshot()
    barrier = threading.Barrier(3)

    def attempt():
        barrier.wait()
        return _update(env, intake, load).status_code

    with ThreadPoolExecutor(3) as pool:
        codes = [f.result() for f in [pool.submit(attempt) for _ in range(3)]]
    assert codes == [409, 409, 409]
    assert env.snapshot() == before


def test_concurrent_same_customer_updates_converge(env):
    """Two operators who opened the load at the same version: both pass the
    customer checks, exactly one writes and the other is refused as stale
    (LC-01B.2 - an identical result is not proof the second request was
    applied). Before LC-01B.2 both returned 200."""
    from tests.version_support import current_load_revision, current_work_item_revision

    env.customer(NBSP_A)
    intake, load, _ = _confirmed_update(env, NBSP_A, NBSP_A)
    opened = {"expected_row_revision": current_work_item_revision(env.engine, intake),
              "expected_load_row_revision": current_load_revision(env.engine, load)}
    barrier = threading.Barrier(2)

    def attempt():
        barrier.wait()
        return env.post(intake, "update-load", {"load_id": load, "approved_fields": {"Warehouse": "Owner Dock"},
                                                **opened}).status_code

    with ThreadPoolExecutor(2) as pool:
        codes = [f.result() for f in [pool.submit(attempt) for _ in range(2)]]
    assert sorted(codes) == [200, 409]
    assert _warehouse(env, load) == "Owner Dock"
