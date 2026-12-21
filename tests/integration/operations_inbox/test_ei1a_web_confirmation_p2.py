"""EI-1A-WEB-01-P2-CLOSURE: stable customer identity (P2-01), optimistic
confirmation concurrency (P2-02), current-account authorization on the read
path (P2-03) and idempotent confirmation history (P3-01).

Real FastAPI and application commands on disposable PostgreSQL, sharing the
fixtures of test_ei1a_web_confirmation_state.py. A refused confirmation
leaves every table unchanged and the authoritative confirmation in place.
"""
import os
import threading
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox.harness import protected_confirmation
from tests.integration.operations_inbox.test_ei1a_web_confirmation_state import (  # noqa: F401 (fixture)
    env,
    intake,
    snapshot,
    state,
)

# The shared fixture's module marker is not imported with it.
pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

GULF = "Gulf Coast Retail Distribution"


def selection(observed, name):
    """The request the Web Inbox sends for a candidate it displayed."""
    candidate = next(c for c in observed["candidates"] if c["company_name"] == name)
    return {
        "customer": candidate["company_name"],
        "customer_id": candidate["customer_id"],
        "expected_revision": observed["confirmation_revision"],
        "expected_evidence_fingerprint": observed["evidence_fingerprint"],
    }


def post_confirm(client, headers, item, body):
    return client.post(f"/api/v1/work-items/{item}/confirm-customer", headers=headers, json=body)


def history(engine, item):
    with engine.connect() as conn:
        return conn.execute(text("""
            select id, metadata->>'customer_id' as customer_id, metadata->>'customer' as customer
            from dispatcher_actions where intake_id = :i and action_type = 'work_item_customer_confirmed'
            order by id
        """), {"i": item}).mappings().all()


def refused(response, reason):
    assert response.status_code == 409, response.text
    assert f"({reason})" in response.json()["error"]["message"], response.text


# --- P2-01: stable customer identity -------------------------------------

def test_renamed_customer_with_reassigned_name_cannot_redirect_the_confirmation(env):
    engine, client, headers = env
    name = f"Rename Target Freight {uuid4().hex[:6]}"
    with engine.begin() as conn:
        conn.execute(text("insert into customers (company_name) values (:n)"), {"n": name})
    item = intake(engine, "Booking Number: EIP-201\n")
    observed = state(client, headers["dispatcher"], item)
    body = selection(observed, name)

    # While the operator decides, the selected record is renamed and its old
    # name is given to a different record.
    with engine.begin() as conn:
        conn.execute(text("update customers set company_name = :n where id = :i"),
                     {"n": f"{name} (Former)", "i": int(body["customer_id"])})
        new_id = conn.execute(text("insert into customers (company_name) values (:n) returning id"),
                              {"n": name}).scalar_one()
    before = snapshot(engine)
    refused(post_confirm(client, headers["dispatcher"], item, body), "customer_identity_changed")
    assert snapshot(engine) == before
    assert history(engine, item) == []

    # A fresh look shows the new record under that name; confirming it binds its own id.
    fresh = state(client, headers["dispatcher"], item)
    chosen = selection(fresh, name)
    assert chosen["customer_id"] == str(new_id) != body["customer_id"]
    assert post_confirm(client, headers["dispatcher"], item, chosen).status_code == 200
    assert [row["customer_id"] for row in history(engine, item)] == [str(new_id)]


def test_an_id_and_name_that_do_not_identify_one_record_are_refused(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-202\n")
    observed = state(client, headers["dispatcher"], item)
    body = {**selection(observed, GULF), "customer": "Example"}  # Example's name, Gulf's id
    before = snapshot(engine)
    refused(post_confirm(client, headers["dispatcher"], item, body), "customer_identity_changed")
    unknown = {**selection(observed, GULF), "customer_id": "9223372036854775807"}
    refused(post_confirm(client, headers["dispatcher"], item, unknown), "customer_not_found")
    assert snapshot(engine) == before


def test_a_selection_must_be_complete(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-203\n")
    observed = state(client, headers["dispatcher"], item)
    body = selection(observed, GULF)
    for missing in ("customer_id", "expected_revision", "expected_evidence_fingerprint"):
        partial = {k: v for k, v in body.items() if k != missing}
        assert post_confirm(client, headers["dispatcher"], item, partial).status_code == 422
    for field, bad in (("customer_id", "12.0"), ("expected_revision", "-1"), ("expected_revision", "x"),
                       ("expected_evidence_fingerprint", "not-a-fingerprint")):
        assert post_confirm(client, headers["dispatcher"], item, {**body, field: bad}).status_code == 422
    assert history(engine, item) == []


# --- P2-02: optimistic confirmation concurrency ----------------------------

def test_two_confirmations_from_one_observed_revision_cannot_both_succeed(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-204\n")
    observed = state(client, headers["dispatcher"], item)
    assert observed["confirmation_revision"] == "0" and len(observed["evidence_fingerprint"]) == 64

    first = post_confirm(client, headers["dispatcher"], item, selection(observed, "Example"))
    assert first.status_code == 200, first.text
    before = snapshot(engine)
    refused(post_confirm(client, headers["manager"], item, selection(observed, GULF)), "customer_confirmation_conflict")
    assert snapshot(engine) == before
    after = state(client, headers["dispatcher"], item)
    assert (after["authorized_customer"], after["confirmation_revision"]) == ("Example", first.json()["confirmation_id"])


def test_concurrent_competing_confirmations_record_exactly_one(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-205\n")
    observed = state(client, headers["dispatcher"], item)
    bodies = [selection(observed, "Example"), selection(observed, GULF)]
    barrier = threading.Barrier(2)
    results = [None, None]

    def run(index):
        barrier.wait()
        results[index] = post_confirm(client, headers["dispatcher"], item, bodies[index])

    threads = [threading.Thread(target=run, args=(i,)) for i in (0, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.status_code for r in results) == [200, 409]
    loser = next(r for r in results if r.status_code == 409)
    assert "(customer_confirmation_conflict)" in loser.json()["error"]["message"]
    winner = next(r for r in results if r.status_code == 200).json()
    rows = history(engine, item)
    assert [str(row["id"]) for row in rows] == [winner["confirmation_id"]]
    assert state(client, headers["dispatcher"], item)["authorized_customer"] == winner["customer"]


def test_evidence_changed_after_observation_is_refused(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-206\n")
    observed = state(client, headers["dispatcher"], item)
    with engine.begin() as conn:
        conn.execute(text("update order_intake set raw_text = raw_text || 'Revised.' where id = :i"), {"i": item})
    before = snapshot(engine)
    refused(post_confirm(client, headers["dispatcher"], item, selection(observed, GULF)), "customer_evidence_changed")
    assert snapshot(engine) == before


def test_a_stale_request_preserves_the_authoritative_confirmation(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-207\n")
    first_look = state(client, headers["dispatcher"], item)
    assert post_confirm(client, headers["dispatcher"], item, selection(first_look, "Example")).status_code == 200
    second_look = state(client, headers["dispatcher"], item)
    assert post_confirm(client, headers["dispatcher"], item, selection(second_look, GULF)).status_code == 200
    before = snapshot(engine)
    refused(post_confirm(client, headers["dispatcher"], item, selection(first_look, "Another Shipper LLC")),
            "customer_confirmation_conflict")
    assert snapshot(engine) == before
    assert state(client, headers["dispatcher"], item)["authorized_customer"] == GULF


# --- P3-01: idempotent confirmation history ------------------------------

def test_identical_retries_do_not_duplicate_history(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-208\n")
    observed = state(client, headers["dispatcher"], item)
    body = selection(observed, GULF)
    first = post_confirm(client, headers["dispatcher"], item, body)
    retry = post_confirm(client, headers["dispatcher"], item, body)
    assert first.status_code == retry.status_code == 200
    assert retry.json()["confirmation_id"] == first.json()["confirmation_id"]
    assert (first.json()["recorded"], retry.json()["recorded"]) == (True, False)
    assert len(history(engine, item)) == 1


def test_concurrent_identical_retries_record_once(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-209\n")
    body = selection(state(client, headers["dispatcher"], item), GULF)
    barrier = threading.Barrier(3)
    results = []
    lock = threading.Lock()

    def run():
        barrier.wait()
        response = post_confirm(client, headers["dispatcher"], item, body)
        with lock:
            results.append(response)

    threads = [threading.Thread(target=run) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r.status_code for r in results] == [200, 200, 200]
    assert len({r.json()["confirmation_id"] for r in results}) == 1
    assert sorted(r.json()["recorded"] for r in results) == [False, False, True]
    assert len(history(engine, item)) == 1


def test_a_different_customer_or_changed_evidence_is_not_a_retry(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-210\n")
    observed = state(client, headers["dispatcher"], item)
    assert post_confirm(client, headers["dispatcher"], item, selection(observed, GULF)).status_code == 200
    # Same observed revision, different customer: a conflict, not a retry.
    refused(post_confirm(client, headers["dispatcher"], item, selection(observed, "Example")), "customer_confirmation_conflict")
    # Changed evidence: the same customer again is a genuine re-confirmation, recorded.
    with engine.begin() as conn:
        conn.execute(text("update order_intake set raw_text = raw_text || 'Revised.' where id = :i"), {"i": item})
    stale = state(client, headers["dispatcher"], item)
    assert stale["state"] == "stale"
    again = post_confirm(client, headers["dispatcher"], item, selection(stale, GULF))
    assert again.status_code == 200 and again.json()["recorded"] is True
    assert [row["customer"] for row in history(engine, item)] == [GULF, GULF]


# --- P2-03: current account authorization on the read path ----------------

def _set_account(engine, role_header_email, **values):
    with engine.begin() as conn:
        for column, value in values.items():
            conn.execute(text(f"update app_users set {column} = :v where lower(email) = lower(:e)"),
                         {"v": value, "e": role_header_email})


def _email_for(engine, role):
    with engine.connect() as conn:
        return conn.execute(text("select email from app_users where role = :r order by id desc limit 1"),
                            {"r": role}).scalar_one()


@pytest.mark.parametrize("change", [{"is_active": False}, {"role": "accounting"}])
def test_disabled_or_demoted_session_gets_no_candidate_directory(env, change):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-211\n")
    assert state(client, headers["dispatcher"], item)["candidates"]  # before: a full directory
    email = _email_for(engine, "dispatcher")
    _set_account(engine, email, **change)

    response = client.get(f"/api/v1/work-items/{item}/customer-confirmation", headers=headers["dispatcher"])
    if change.get("is_active") is False:
        assert response.status_code == 403
    else:
        assert response.status_code == 200
        body = response.json()
        assert (body["candidates"], body["can_confirm"], body["candidates_truncated"]) == ([], False, False)
    # The command refuses the same session too, with a complete protected
    # selection (so the refusal is authorization, not validation).
    assert client.post(f"/api/v1/work-items/{item}/confirm-customer", headers=headers["dispatcher"],
                       json=protected_confirmation(item, "Example")).status_code == 403
    assert history(engine, item) == []


def test_reinstated_account_sees_the_directory_again(env):
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-212\n")
    email = _email_for(engine, "dispatcher")
    _set_account(engine, email, role="accounting")
    assert state(client, headers["dispatcher"], item)["can_confirm"] is False
    _set_account(engine, email, role="dispatcher")
    restored = state(client, headers["dispatcher"], item)
    assert restored["can_confirm"] is True and restored["candidates"]


def test_a_retry_is_not_idempotent_when_the_recorded_role_no_longer_authorizes(env):
    """FINAL-CLOSURE (R-02): the identical-retry shortcut also requires the
    latest confirmation's recorded role to still grant confirmation, as
    resolve_customer_authority does; otherwise the retry is recorded anew."""
    engine, client, headers = env
    item = intake(engine, "Booking Number: EIP-213\n")
    first = post_confirm(client, headers["dispatcher"], item, selection(state(client, headers["dispatcher"], item), GULF))
    assert first.status_code == 200
    # The recorded role stops granting confirmation (e.g. a permission change).
    with engine.begin() as conn:
        conn.execute(text("""
            update dispatcher_actions set metadata = jsonb_set(metadata, '{role}', '"accounting"')
            where id = :id
        """), {"id": int(first.json()["confirmation_id"])})
    unauthorized = state(client, headers["dispatcher"], item)
    assert unauthorized["state"] == "needs_confirmation"  # the row no longer authorizes
    assert unauthorized["confirmation_revision"] == first.json()["confirmation_id"]

    retry = post_confirm(client, headers["dispatcher"], item, selection(unauthorized, GULF))
    assert retry.status_code == 200 and retry.json()["recorded"] is True
    assert retry.json()["confirmation_id"] != first.json()["confirmation_id"]
    assert len(history(engine, item)) == 2
    assert state(client, headers["dispatcher"], item)["state"] == "confirmed"
