"""EI-1A review round 3 (reviewed HEAD c6f8cb0): F1 legacy provenance,
F2 attachment authority under email-evidence downgrade, F4 allowed actions.

The database holds records written by earlier PR #29 revisions next to
records written by the current code: legacy_ingest runs genuine MIME
ingestion with an earlier revision's own code (a git worktree, in a
subprocess) against the same disposable database, and the current code then
routes, offers actions, confirms and mutates. Current-code records use
mime_ingest (production email_client MIME decoding plus the unchanged sync
engine). Every refusal is checked against complete snapshots (zero writes).
Synthetic data only.
"""
import os

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox.harness import require_scratch_database_url
from tests.integration.operations_inbox.legacy_ingest import (
    ROUND_1_HEAD,
    ROUND_2_HEAD,
    ingest_mime_at,
    remove_worktrees,
)
from tests.integration.operations_inbox.mime_ingest import ingest_mime
from tests.integration.operations_inbox.test_ei1a_customer_identity import _booking, env  # noqa: F401
from tests.integration.operations_inbox.test_ei1a_provenance_attachments_routing import (
    _attachment,
    _email,
    _refused,
    _state,
    _update,
)
from tests.integration.operations_inbox.harness import protected_confirmation

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

ZWSP_A, PLAIN_B = "Harbor​Logistics", "HarborLogistics"
NBSP_A, SPACE_B, GLOBEX = "Harbor Logistics", "Harbor Logistics", "Globex Freight"


@pytest.fixture(scope="module", autouse=True)
def _cleanup_worktrees():
    yield
    remove_worktrees()


def _legacy(revision, env, body, **kwargs):
    return ingest_mime_at(revision, env.engine, require_scratch_database_url(), body, **kwargs)


def _confirm(env, intake, customer):
    return env.post(intake, "confirm-customer", protected_confirmation(intake, customer))


# --- F1: legacy provenance ---------------------------------------------------

def test_f1_legacy_marker_with_normalized_name_cannot_authorize_wrong_customer(env):
    """Round-1 code stored "HarborLogistics" as the raw spelling of
    "Harbor<U+200B>Logistics". The same email ingested by the current code
    keeps its customer. The legacy record never authorizes B's load from its
    marker: renewed confirmation, limited to the records it could be."""
    env.customer(ZWSP_A)
    env.customer(PLAIN_B)
    env.customer(GLOBEX)
    booking_b, booking_a = _booking(), _booking()
    load_b = env.load(booking_b, PLAIN_B)
    load_a = env.load(booking_a, ZWSP_A, "TGHU8765432")

    legacy = _legacy(ROUND_1_HEAD, env, _email(booking_b, ZWSP_A))
    current = ingest_mime(env.engine, _email(booking_b, ZWSP_A))
    own = ingest_mime(env.engine, _email(booking_a, ZWSP_A))

    _, _, legacy_parsed, actions = _state(env, legacy)
    [marker] = legacy_parsed["_customer_raw_evidence"]
    assert marker["raw_value"] == PLAIN_B and "_customer_provenance_version" not in legacy_parsed
    assert "update_existing_load" not in actions
    _refused(env, lambda: _update(env, legacy, load_b), "customer_provenance_unverified")
    _refused(env, lambda: _confirm(env, legacy, GLOBEX), "customer_evidence_mismatch")

    # Current-code records in the same database: raw spelling kept, versioned.
    _, _, parsed, actions = _state(env, current)
    assert parsed["_customer_provenance_version"] == 2
    assert parsed["_customer_raw_evidence"][0]["raw_value"] == ZWSP_A
    assert "update_existing_load" not in actions
    _refused(env, lambda: _update(env, current, load_b), "customer_mismatch")
    matched, _, _, actions = _state(env, own)
    assert matched == load_a and "update_existing_load" in actions
    assert _update(env, own, load_a).status_code == 200

    # The dispatcher reconfirms the legacy record: A is eligible but does not
    # own B's load; only a B confirmation authorizes B's load.
    assert _confirm(env, legacy, ZWSP_A).status_code == 200
    _, _, _, actions = _state(env, legacy)
    assert "update_existing_load" not in actions
    _refused(env, lambda: _update(env, legacy, load_b), "customer_mismatch")
    assert _confirm(env, legacy, PLAIN_B).json()["customer"] == PLAIN_B
    _, _, _, actions = _state(env, legacy)
    assert "update_existing_load" in actions
    assert _update(env, legacy, load_b).status_code == 200


def test_f1_legacy_marker_with_one_possible_customer_continues_after_confirmation(env):
    """Round 4: a legacy label never authorizes on its own, even when one
    customer-master record matches it today; confirmation restores the
    workflow."""
    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    legacy = _legacy(ROUND_1_HEAD, env, _email(booking, SPACE_B))
    _, _, parsed, actions = _state(env, legacy)
    assert isinstance(parsed.get("_customer_raw_evidence"), list) and "_customer_provenance_version" not in parsed
    assert "update_existing_load" not in actions
    _refused(env, lambda: _update(env, legacy, load_b), "customer_provenance_unverified")
    assert _confirm(env, legacy, SPACE_B).status_code == 200
    _, _, _, actions = _state(env, legacy)
    assert "update_existing_load" in actions
    assert _update(env, legacy, load_b).status_code == 200


def test_f1_round2_legacy_marker_is_revalidated_too(env):
    """Round-2 markers were right for U+200B but carry no version: they are
    revalidated like every unversioned marker (collision -> confirmation)."""
    env.customer(ZWSP_A)
    env.customer(PLAIN_B)
    booking_a = _booking()
    load_a = env.load(booking_a, ZWSP_A)
    legacy = _legacy(ROUND_2_HEAD, env, _email(booking_a, ZWSP_A))
    _, _, parsed, actions = _state(env, legacy)
    assert parsed["_customer_raw_evidence"][0]["raw_value"] == ZWSP_A
    assert "update_existing_load" not in actions
    _refused(env, lambda: _update(env, legacy, load_a), "customer_provenance_unverified")
    assert _confirm(env, legacy, ZWSP_A).status_code == 200
    assert _update(env, legacy, load_a).status_code == 200


# --- F2: attachment authority under email-evidence downgrade ------------------

def _downgraded_body(booking, label):
    # A trailing line holding only U+200B: round-2 raw alignment failed on it.
    return _email(booking, label) + "​\n"


def _customers(env):
    return {name: env.customer(name) for name in (NBSP_A, SPACE_B, GLOBEX)}


def test_f2_round2_alignment_failure_keeps_the_attachment_claim(env):
    """Round-2 code could not align the raw email and marked its labels
    unavailable. The attachment's raw "Harbor<NBSP>Logistics" still decides:
    an unrelated customer cannot be confirmed, the attachment customer's own
    load is updated, any other load is refused."""
    _customers(env)
    booking_a, booking_g = _booking(), _booking()
    load_a = env.load(booking_a, NBSP_A)
    load_g = env.load(booking_g, GLOBEX, "TGHU8765432")

    unrelated = _legacy(ROUND_2_HEAD, env, _downgraded_body(booking_g, NBSP_A),
                        attachments=_attachment(NBSP_A, booking_g))
    _, _, parsed, actions = _state(env, unrelated)
    assert parsed.get("_customer_raw_evidence_unavailable") is True and "_customer_raw_evidence" not in parsed
    claims = [c for a in parsed["_operations_attachments"] for c in a["parsed_data"]["_field_candidates"]
              if c["field"] == "Customer"]
    assert claims and claims[0]["source"] == "document" and claims[0]["raw_value"] == NBSP_A
    assert "update_existing_load" not in actions
    _refused(env, lambda: _confirm(env, unrelated, GLOBEX), "customer_evidence_mismatch")
    _refused(env, lambda: _confirm(env, unrelated, SPACE_B), "customer_evidence_mismatch")
    _refused(env, lambda: _update(env, unrelated, load_g), "customer_mismatch")

    own = _legacy(ROUND_2_HEAD, env, _downgraded_body(booking_a, NBSP_A),
                  attachments=_attachment(NBSP_A, booking_a))
    _, _, _, actions = _state(env, own)
    assert "update_existing_load" in actions or "link_to_load" in actions
    assert _update(env, own, load_a).status_code == 200


@pytest.fixture
def lost_raw(monkeypatch):
    """Raw alignment failure in the current code (failure injection; the
    rest of ingestion is genuine)."""
    from services import email_parser

    monkeypatch.setattr(email_parser, "latest_message_raw_text", lambda body: None)


def test_f2_current_downgrade_keeps_document_authority(env, lost_raw):
    _customers(env)
    booking_a, booking_g = _booking(), _booking()
    load_a = env.load(booking_a, NBSP_A)
    load_g = env.load(booking_g, GLOBEX, "TGHU8765432")
    intake = ingest_mime(env.engine, _email(booking_a, NBSP_A), attachments=_attachment(NBSP_A, booking_a))
    matched, _, parsed, actions = _state(env, intake)
    assert parsed["_customer_raw_evidence_unavailable"] is True and parsed["_customer_provenance_version"] == 2
    assert matched == load_a and "update_existing_load" in actions
    _refused(env, lambda: _confirm(env, intake, GLOBEX), "customer_evidence_mismatch")
    _refused(env, lambda: _update(env, intake, load_g), "customer_mismatch")
    assert _update(env, intake, load_a).status_code == 200


def test_f2_downgraded_email_contradicting_the_attachment_fails_closed(env, lost_raw):
    _customers(env)
    booking = _booking()
    load_g = env.load(booking, GLOBEX)
    intake = ingest_mime(env.engine, _email(booking, NBSP_A), attachments=_attachment(GLOBEX, booking))
    matched, queue, _, actions = _state(env, intake)
    assert (matched, queue) == (None, "Review")
    assert not {"update_existing_load", "create_load"} & set(actions)
    for call in (lambda: _update(env, intake, load_g), lambda: env.post(intake, "link-load", {"load_id": load_g}),
                 lambda: _confirm(env, intake, GLOBEX)):
        _refused(env, call, "conflicting_customer")


def test_f2_downgraded_email_without_attachment_limits_confirmation(env, lost_raw):
    """No document: the weak email label still limits confirmation to the
    records it could be (NBSP or regular-space Harbor), never Globex."""
    _customers(env)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    intake = ingest_mime(env.engine, _email(booking, NBSP_A))
    _refused(env, lambda: _update(env, intake, load_b), "customer_provenance_unverified")
    _refused(env, lambda: _confirm(env, intake, GLOBEX), "customer_evidence_mismatch")
    assert _confirm(env, intake, SPACE_B).status_code == 200
    _, _, _, actions = _state(env, intake)
    assert "update_existing_load" in actions
    assert _update(env, intake, load_b).status_code == 200


def test_f2_trailing_zero_width_line_no_longer_breaks_raw_alignment(env):
    _customers(env)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    intake = ingest_mime(env.engine, _downgraded_body(booking, NBSP_A), attachments=_attachment(NBSP_A, booking))
    matched, _, parsed, actions = _state(env, intake)
    assert parsed["_customer_raw_evidence"][0]["raw_value"] == NBSP_A
    assert "_customer_raw_evidence_unavailable" not in parsed
    assert matched == load_a and "update_existing_load" in actions
    assert _update(env, intake, load_a).status_code == 200


def test_f2_attachment_only_same_customer_still_works_after_downgrade(env, lost_raw):
    _customers(env)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    intake = ingest_mime(env.engine, _email(booking) + "Note: see attachment\n",
                         attachments=_attachment(NBSP_A, booking))
    _, _, parsed, actions = _state(env, intake)
    assert parsed["_customer_raw_evidence_unavailable"] is True
    assert "update_existing_load" in actions
    assert _update(env, intake, load_a).status_code == 200


# --- F4: allowed actions follow the load's current state ----------------------

def _set_load(env, load, **columns):
    assignments = ", ".join(f"{column} = :{column}" for column in columns)
    with env.engine.begin() as conn:
        conn.execute(text(f"update loads set {assignments} where id = :id"), {**columns, "id": load})


def test_f4_booking_change_on_the_matched_load_suppresses_update(env):
    env.customer(SPACE_B)
    booking = _booking()
    load = env.load(booking, SPACE_B)
    intake = ingest_mime(env.engine, _email(booking, SPACE_B))
    matched, _, _, actions = _state(env, intake)
    assert matched == load and "update_existing_load" in actions

    _set_load(env, load, booking_number=_booking())
    _, _, _, actions = _state(env, intake)
    assert "update_existing_load" not in actions
    _refused(env, lambda: _update(env, intake, load), "no_match")
    _refused(env, lambda: env.post(intake, "link-load", {"load_id": load}), "no_match")

    _set_load(env, load, booking_number=booking)  # evidence names the load again
    _, _, _, actions = _state(env, intake)
    assert "update_existing_load" in actions
    assert _update(env, intake, load).status_code == 200


def test_f4_owner_change_on_the_matched_load_suppresses_update(env):
    env.customer(SPACE_B)
    env.customer(GLOBEX)
    booking = _booking()
    load = env.load(booking, SPACE_B)
    intake = ingest_mime(env.engine, _email(booking, SPACE_B))
    _set_load(env, load, customer=GLOBEX)
    _, _, _, actions = _state(env, intake)
    assert "update_existing_load" not in actions
    _refused(env, lambda: _update(env, intake, load), "customer_mismatch")
