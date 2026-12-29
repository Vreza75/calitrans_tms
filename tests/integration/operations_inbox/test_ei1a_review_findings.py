"""EI-1A independent review findings (reviewed HEAD 6e48119), reconciled on
the master-integrated branch.

Disposable PostgreSQL, synthetic records, real email ingestion through
sync_operations_email_engine and the FastAPI commands. Every rejection is
checked against complete persisted snapshots (Env.snapshot: full rows of
loads, status_events, order_intake, drafts, documents, communications,
domain_events, dispatcher_actions, customers, app_users).

F1  An inline security banner defeated raw-evidence alignment, so a label
    naming customer A ("Harbor<NBSP>Logistics") authorized customer B
    ("Harbor Logistics").
F2  A document's customer claim was compared by its normalized value only,
    so a document naming A passed as B.
F3  Two concurrent updates of one load share-locked it and deadlocked on
    the write.
F4  Labels naming two customer-master records were routed as an actionable
    existing-load match.
F5  An ownership-lookup outage surfaced as a generic 400, not
    lookup_unavailable.
"""
import os
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from tests.version_support import current_load_revision, current_work_item_revision
from api.main import app
from tests.integration.operations_inbox.test_ei1a_customer_identity import _booking, env  # noqa: F401
from tests.integration.operations_inbox.test_ei1a_raw_customer_evidence import (
    OTHER_CONTAINER,
    SPACE_B,
    _update,
    ingest,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

A = "Harbor\u00a0Logistics"  # distinct customer-master record from SPACE_B in PostgreSQL
BANNER = ("CAUTION: This email originated from outside of the organization. "
          "Do not click links or open attachments unless you recognize the sender.")


def _two_customers(env):
    env.customer(A)
    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    load_a = env.load(_booking(), A, OTHER_CONTAINER)
    return booking, load_b, load_a


def _parsed(env, intake):
    with env.engine.connect() as conn:
        return conn.execute(text("select parsed_data from order_intake where id = :i"), {"i": intake}).scalar_one()


def _refused(env, call, reason):
    before = env.snapshot()
    response = call()
    assert response.status_code == 409, response.text
    assert reason in response.json()["error"]["message"], response.text
    assert env.snapshot() == before


# --- F1: security banners and raw customer evidence -------------------------

BANNER_BODIES = {
    "top": "{banner}\n\nPlease update the delivery.\nCustomer: {label}\nBooking Number: {booking}\n",
    "between-lines": "Please update the delivery.\n{banner}\nCustomer: {label}\nBooking Number: {booking}\n",
    "after-label": "Please update the delivery.\nCustomer: {label}\n{banner}\nBooking Number: {booking}\n",
    "several": "{banner}\nPlease update the delivery.\n{banner}\nCustomer: {label}\n{banner}\nBooking Number: {booking}\n",
}


@pytest.mark.parametrize("placement", sorted(BANNER_BODIES))
def test_f1_banner_cannot_drop_raw_evidence_or_swap_the_customer(env, tmp_path, placement):
    booking, load_b, load_a = _two_customers(env)
    body = BANNER_BODIES[placement].format(banner=BANNER, label=A, booking=booking)
    intake = ingest(env, tmp_path, body)  # asserts the raw spelling is stored
    assert [c["raw_value"] for c in _parsed(env, intake)["_customer_raw_evidence"]] == [A]
    _refused(env, lambda: _update(env, intake, load_b), "customer_mismatch")

    own_body = BANNER_BODIES[placement].format(banner=BANNER, label=A, booking=_load_booking(env, load_a))
    own = ingest(env, tmp_path, own_body + f"Container Number: {OTHER_CONTAINER}\n")
    assert _update(env, own, load_a).status_code == 200


def _load_booking(env, load):
    with env.engine.connect() as conn:
        return conn.execute(text("select booking_number from loads where id = :i"), {"i": load}).scalar_one()


def test_f1_unalignable_raw_evidence_never_authorizes_from_normalized_labels(env, tmp_path, monkeypatch):
    """If raw spellings cannot be kept and the body holds characters that
    normalization changes, the labels are weak: no update of B's load, and
    not of A's either, until a dispatcher confirms the customer."""
    from services import email_parser

    booking, load_b, load_a = _two_customers(env)
    monkeypatch.setattr(email_parser, "latest_message_raw_text", lambda body: None)
    intake = ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {A}\nBooking Number: {booking}\n",
                    require_raw_evidence=False)
    parsed = _parsed(env, intake)
    assert "_customer_raw_evidence" not in parsed and parsed["_customer_raw_evidence_unavailable"] is True
    _refused(env, lambda: _update(env, intake, load_b), "requires review")
    own = ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {A}\n"
                                f"Booking Number: {_load_booking(env, load_a)}\nContainer Number: {OTHER_CONTAINER}\n",
                 require_raw_evidence=False)
    _refused(env, lambda: _update(env, own, load_a), "requires review")


def test_f1_ascii_only_body_without_raw_evidence_is_unaffected(env, tmp_path, monkeypatch):
    """Control: with no normalization-sensitive characters the normalized
    label is the raw label, so losing alignment changes nothing."""
    from services import email_parser

    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    monkeypatch.setattr(email_parser, "latest_message_raw_text", lambda body: None)
    intake = ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {SPACE_B}\nBooking Number: {booking}\n",
                    require_raw_evidence=False)
    assert "_customer_raw_evidence_unavailable" not in _parsed(env, intake)
    assert _update(env, intake, load_b).status_code == 200


# --- F2: email versus document customer claims ------------------------------

def _document(text_body):
    from services.operations_attachment_service import parse_operations_attachment_bytes

    return parse_operations_attachment_bytes(text_body.encode(), "order.txt", "text/plain")[1]


def _guard(intake, fields, load):
    from application.work_items.email_matching import require_email_load_match
    from db_client import transaction

    with transaction() as conn:
        return require_email_load_match(conn, intake, approved_fields=fields, load_id=load)


@pytest.mark.parametrize("email_label, document_label, reason", [
    pytest.param(SPACE_B, A, "conflicting_customer", id="email-B-document-A"),
    pytest.param(A, SPACE_B, "customer_mismatch", id="email-A-document-B"),
])
def test_f2_document_naming_another_customer_cannot_authorize(env, tmp_path, email_label, document_label, reason):
    from application.exceptions import ConflictError

    booking, load_b, load_a = _two_customers(env)
    target = load_b if email_label == SPACE_B else load_a
    target_booking = booking if target == load_b else _load_booking(env, load_a)
    extra = "" if target == load_b else f"Container Number: {OTHER_CONTAINER}\n"
    intake = ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {email_label}\n"
                                   f"Booking Number: {target_booking}\n{extra}")
    fields = _document(f"Delivery order\nCustomer: {document_label}\nBooking Number: {target_booking}\n")
    before = env.snapshot()
    with pytest.raises(ConflictError, match=reason):
        _guard(intake, fields, target)
    assert env.snapshot() == before


def test_f2_contradictory_labels_inside_one_document_conflict(env, tmp_path):
    from application.exceptions import ConflictError

    booking, load_b, _ = _two_customers(env)
    intake = ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {SPACE_B}\nBooking Number: {booking}\n")
    fields = _document(f"Customer: {SPACE_B}\nShipper\nCustomer: {A}\nBooking Number: {booking}\n")
    with pytest.raises(ConflictError, match="conflicting_customer"):
        _guard(intake, fields, load_b)


@pytest.mark.parametrize("document_label, mastered", [
    pytest.param(SPACE_B, (A, SPACE_B), id="document-agrees"),
    pytest.param(A, (SPACE_B,), id="typographic-nbsp-when-only-B-exists"),
])
def test_f2_consistent_document_still_authorizes(env, tmp_path, document_label, mastered):
    for name in mastered:
        env.customer(name)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    intake = ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {SPACE_B}\nBooking Number: {booking}\n")
    assert _guard(intake, _document(f"Customer: {document_label}\nBooking Number: {booking}\n"), load_b) == SPACE_B


def test_f2_persisted_document_label_is_kept_beside_raw_email_evidence(env, tmp_path):
    """A document-source label persisted on the intake survives the raw
    email evidence replacing the email's own labels, so it still conflicts."""
    import json

    booking, load_b, _ = _two_customers(env)
    intake = ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {SPACE_B}\nBooking Number: {booking}\n")
    from services.load_matching_service import CUSTOMER_PROVENANCE_VERSION

    document_candidate = {"field": "Customer", "value": SPACE_B, "raw_value": A, "source": "document",
                          "method": "document_label", "valid": True}
    attachment = {"filename": "delivery_order.txt", "customer_provenance_version": CUSTOMER_PROVENANCE_VERSION,
                  "parsed_data": {"_field_candidates": [document_candidate]}}
    with env.engine.begin() as conn:
        conn.execute(text("""
            update order_intake set parsed_data = jsonb_set(parsed_data, '{_operations_attachments}',
                coalesce(parsed_data->'_operations_attachments', '[]'::jsonb) || cast(:c as jsonb)) where id = :i
        """), {"c": json.dumps([attachment]), "i": intake})
    _refused(env, lambda: _update(env, intake, load_b), "conflicting_customer")


# --- F3: concurrent updates of one load -------------------------------------

def test_f3_concurrent_updates_of_one_load_serialize_without_deadlock(env, tmp_path, monkeypatch):
    """Both commands are held right after the ownership check (where the old
    FOR SHARE lock let both proceed and then deadlock on the write).

    LC-01B.2: both operators opened the load at the same version, so the
    commands still serialize without a deadlock, but only the first writes;
    the second is refused as stale (409) with no write. Before LC-01B.2 both
    returned 200 and the last writer won."""
    from application.work_items import email_matching

    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    intakes = [ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {SPACE_B}\nBooking Number: {booking}\n")
               for _ in range(2)]
    barrier = threading.Barrier(2)
    original = email_matching.require_load_ownership

    def held(conn, authority, load_id, *, lock=True):
        original(conn, authority, load_id, lock=lock)
        if not lock:  # read path (capability hint), not the command
            return
        try:
            barrier.wait(timeout=3)
        except threading.BrokenBarrierError:
            pass  # the other command is (correctly) waiting for the row lock

    monkeypatch.setattr(email_matching, "require_load_ownership", held)
    results = {}
    version = current_load_revision(env.engine, load_b)  # both operators opened load B at this revision
    item_revisions = {index: current_work_item_revision(env.engine, intakes[index]) for index in (0, 1)}

    def run(index):
        response = TestClient(app).post(
            f"/api/v1/work-items/{intakes[index]}/update-load", headers=env.headers["dispatcher"],
            json={"load_id": load_b, "approved_fields": {"Warehouse": f"Dock {index}"}, "fill_blank_only": False,
                  "expected_row_revision": item_revisions[index], "expected_load_row_revision": version})
        results[index] = (response.status_code, response.text)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert sorted(status for status, _ in results.values()) == [200, 409], results
    winner = next(index for index, (status, _) in results.items() if status == 200)
    with env.engine.connect() as conn:
        warehouse = conn.execute(text("select warehouse from loads where id = :i"), {"i": load_b}).scalar_one()
        communications = conn.execute(text("select count(*) from load_communications where load_id = :i"),
                                      {"i": load_b}).scalar_one()
    assert warehouse == f"Dock {winner}" and communications == 1


# --- F4: contradictory labels are not actionable matches --------------------

def _routing(env, intake):
    with env.engine.connect() as conn:
        matched, queue = conn.execute(text("select matched_load_id, work_queue from order_intake where id = :i"),
                                      {"i": intake}).one()
    detail = env.client.get(f"/api/v1/work-items/{intake}", headers=env.headers["dispatcher"]).json()
    return matched, queue, detail["allowed_actions"]


def test_f4_labels_naming_two_master_customers_route_to_review(env, tmp_path):
    booking, load_b, _ = _two_customers(env)
    intake = ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {A}\nCustomer: {SPACE_B}\n"
                                   f"Booking Number: {booking}\n")
    matched, queue, actions = _routing(env, intake)
    assert (matched, queue) == (None, "Review")
    assert "update_existing_load" not in actions
    # The marker records the command guard's own basis (one shared decision).
    assert _parsed(env, intake)["_customer_identity_review"] == "conflicting_customer"
    # The manual link stays offered for an unmatched item, and the guard refuses it.
    _refused(env, lambda: env.post(intake, "link-load", {"load_id": load_b}), "conflicting_customer")


def test_f4_single_customer_label_still_routes_to_the_existing_load(env, tmp_path):
    booking, load_b, _ = _two_customers(env)
    intake = ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {SPACE_B}\nBooking Number: {booking}\n")
    matched, queue, actions = _routing(env, intake)
    assert (matched, queue) == (load_b, "Existing Loads")
    assert "update_existing_load" in actions


def test_f4_identity_lookup_outage_at_ingestion_routes_to_review(env, tmp_path, monkeypatch):
    from repositories import customer_confirmation_repo

    env.customer(SPACE_B)
    booking = _booking()
    env.load(booking, SPACE_B)

    def outage(*args, **kwargs):
        raise RuntimeError("synthetic customer-master outage")

    monkeypatch.setattr(customer_confirmation_repo, "find_customer_matches", outage)
    intake = ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {SPACE_B}\nBooking Number: {booking}\n")
    matched, queue, actions = _routing(env, intake)
    assert (matched, queue) == (None, "Review") and "update_existing_load" not in actions
    assert _parsed(env, intake)["_customer_identity_review"] == "lookup_unavailable"


# --- F5: ownership-lookup outage classification -----------------------------

@pytest.mark.parametrize("lookup", ["load_customer_ownership", "resolve_customer_id", "same_customer_identity"])
def test_f5_ownership_lookup_outage_is_lookup_unavailable(env, tmp_path, monkeypatch, lookup):
    from repositories import customer_confirmation_repo

    booking = _booking()
    if lookup == "same_customer_identity":
        # Reached only for a label naming no master record against an
        # unmastered load owner.
        load = env.load(booking, "Unmastered Synthetic Shipper")
        label = "Unmastered Synthetic Shipper"
    else:
        env.customer(SPACE_B)
        load = env.load(booking, SPACE_B)
        label = SPACE_B
    intake = ingest(env, tmp_path, f"Please update the delivery.\nCustomer: {label}\nBooking Number: {booking}\n")
    original = getattr(customer_confirmation_repo, lookup)
    calls = {"n": 0}

    def outage(*args, **kwargs):
        # resolve_customer_id is also used earlier (label identity); fail only
        # inside the ownership check, which runs after the load is chosen.
        calls["n"] += 1
        if lookup == "resolve_customer_id" and calls["n"] == 1:
            return original(*args, **kwargs)
        raise RuntimeError("synthetic ownership lookup outage")

    monkeypatch.setattr(customer_confirmation_repo, lookup, outage)
    _refused(env, lambda: _update(env, intake, load), "lookup_unavailable")
