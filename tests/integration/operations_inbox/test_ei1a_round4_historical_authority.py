"""EI-1A review round 4 (reviewed HEAD 241e9e7): F1 historical customer
authority with confirmation freshness, and F2 attachment authority kept
apart from unreliable email labels.

Historical records are written by the actual older ingestion code into the
same disposable database (legacy_ingest: a git worktree of the revision, in
a subprocess, ingesting genuine MIME):
  PRE_MARKER_HEAD  before any raw provenance: normalized email text only,
                   and document candidates stored normalized (no raw_value);
  ROUND_1_HEAD     unversioned raw marker that lost U+200B.
Current records use mime_ingest. Every refusal is checked against complete
business/audit/event snapshots. Synthetic data only.
"""
import os

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox.harness import require_scratch_database_url
from tests.integration.operations_inbox.legacy_ingest import ROUND_1_HEAD, ingest_mime_at, remove_worktrees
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

PRE_MARKER_HEAD = "8f8cc42ec9848804e80156498a73a678bdd28406"  # parent of a827826
HISTORICAL = pytest.mark.parametrize("revision", [PRE_MARKER_HEAD, ROUND_1_HEAD], ids=["pre-marker", "round-1"])

ZWSP_A, PLAIN_B, ZWSP2_C = "Harbor​Logistics", "HarborLogistics", "Harbor​​Logistics"
NBSP_A, SPACE_B, GLOBEX = "Harbor Logistics", "Harbor Logistics", "Globex Freight"


@pytest.fixture(scope="module", autouse=True)
def _cleanup_worktrees():
    yield
    remove_worktrees()


def _legacy(revision, env, body, **kwargs):
    return ingest_mime_at(revision, env.engine, require_scratch_database_url(), body, **kwargs)


def _confirm(env, intake, customer):
    return env.post(intake, "confirm-customer", protected_confirmation(intake, customer))


def _link(env, intake, load):
    return env.post(intake, "link-load", {"load_id": load})


def _rename(env, customer_id, name, *, load=None):
    """A customer-master rename (and, when given, the load records that
    carry the customer's name)."""
    with env.engine.begin() as conn:
        conn.execute(text("update customers set company_name = :n where id = :i"), {"n": name, "i": customer_id})
        if load is not None:
            conn.execute(text("update loads set customer = :n where id = :i"), {"n": name, "i": load})


def _offered(env, intake):
    return "update_existing_load" in _state(env, intake)[3]


# --- F1: historical customer authority ---------------------------------------

@HISTORICAL
def test_f1_rename_never_promotes_a_historical_label(env, revision):
    """Two records share the label's normalized spelling; renaming one
    leaves a single match. The label still never authorizes."""
    a_id = env.customer(ZWSP_A)
    env.customer(PLAIN_B)
    booking = _booking()
    load_b = env.load(booking, PLAIN_B)
    intake = _legacy(revision, env, _email(booking, ZWSP_A))

    assert not _offered(env, intake)
    _refused(env, lambda: _update(env, intake, load_b), "customer_provenance_unverified")
    _rename(env, a_id, "Atlas Corp")                       # now one matching record
    assert not _offered(env, intake)
    _refused(env, lambda: _update(env, intake, load_b), "customer_provenance_unverified")
    _refused(env, lambda: _link(env, intake, load_b), "customer_provenance_unverified")
    # The renamed record is no longer a customer the label could be.
    _refused(env, lambda: _confirm(env, intake, "Atlas Corp"), "customer_evidence_mismatch")
    # Dispatcher confirmation is the path to authority.
    assert _confirm(env, intake, PLAIN_B).status_code == 200
    assert _offered(env, intake)
    assert _update(env, intake, load_b).status_code == 200


@HISTORICAL
def test_f1_additions_and_deletions_never_promote_a_historical_label(env, revision):
    env.customer(SPACE_B)
    booking = _booking()
    load_b = env.load(booking, SPACE_B)
    intake = _legacy(revision, env, _email(booking, SPACE_B))
    _refused(env, lambda: _update(env, intake, load_b), "customer_provenance_unverified")  # one match
    extra = env.customer(NBSP_A)                                                           # two matches
    _refused(env, lambda: _update(env, intake, load_b), "customer_provenance_unverified")
    with env.engine.begin() as conn:
        conn.execute(text("delete from customers where id = :i"), {"i": extra})           # one again
    _refused(env, lambda: _update(env, intake, load_b), "customer_provenance_unverified")
    assert _confirm(env, intake, SPACE_B).json()["customer"] == SPACE_B
    assert _update(env, intake, load_b).status_code == 200


def test_f1_confirmation_is_revalidated_at_every_command(env):
    """A confirmation valid when made stops authorizing once its customer is
    no longer eligible (renamed away from the label), and authorizes again
    only when it is eligible. Exact retries of a valid command succeed."""
    env.customer(ZWSP_A)
    b_id = env.customer(PLAIN_B)
    env.customer(ZWSP2_C)
    booking = _booking()
    load_b = env.load(booking, PLAIN_B)
    intake = _legacy(ROUND_1_HEAD, env, _email(booking, ZWSP_A))

    assert _confirm(env, intake, PLAIN_B).status_code == 200
    assert _update(env, intake, load_b).status_code == 200
    assert _update(env, intake, load_b).status_code == 200      # exact retry

    _rename(env, b_id, "Bravo Freight", load=load_b)            # B still owns load_b, by ID
    assert not _offered(env, intake)
    _refused(env, lambda: _update(env, intake, load_b), "customer_confirmation_stale")
    _refused(env, lambda: _link(env, intake, load_b), "customer_confirmation_stale")
    _refused(env, lambda: _confirm(env, intake, "Bravo Freight"), "customer_evidence_mismatch")

    _rename(env, b_id, PLAIN_B, load=load_b)                    # eligible again
    assert _offered(env, intake)
    assert _update(env, intake, load_b).status_code == 200


def test_f1_deleted_confirmed_customer_no_longer_authorizes(env):
    env.customer(ZWSP_A)
    b_id = env.customer(PLAIN_B)
    booking = _booking()
    load_b = env.load(booking, PLAIN_B)
    intake = _legacy(ROUND_1_HEAD, env, _email(booking, ZWSP_A))
    assert _confirm(env, intake, PLAIN_B).status_code == 200
    with env.engine.begin() as conn:
        conn.execute(text("delete from customers where id = :i"), {"i": b_id})
    _refused(env, lambda: _update(env, intake, load_b), "customer_confirmation_stale")


def test_f1_current_records_keep_their_authority_beside_historical_ones(env):
    """Same database, same email: the current record keeps its customer and
    its exact retry; the historical one needs confirmation."""
    env.customer(ZWSP_A)
    env.customer(PLAIN_B)
    booking = _booking()
    load_a = env.load(booking, ZWSP_A)
    historical = _legacy(ROUND_1_HEAD, env, _email(booking, ZWSP_A))
    current = ingest_mime(env.engine, _email(booking, ZWSP_A))
    _refused(env, lambda: _update(env, historical, load_a), "customer_provenance_unverified")
    assert _offered(env, current)
    assert _update(env, current, load_a).status_code == 200
    assert _update(env, current, load_a).status_code == 200    # exact retry


# --- F2: attachment authority -------------------------------------------------

@HISTORICAL
def test_f2_historical_attachment_only_claim_decides_identity(env, revision):
    """The older code stored the document candidate normalized; its
    persisted source text (text_preview) restores "Harbor<NBSP>Logistics".
    It authorizes A, refuses B's load, and B cannot be confirmed."""
    for name in (NBSP_A, SPACE_B, GLOBEX):
        env.customer(name)
    booking_a, booking_b = _booking(), _booking()
    load_a = env.load(booking_a, NBSP_A)
    load_b = env.load(booking_b, SPACE_B, "TGHU8765432")

    own = _legacy(revision, env, _email(booking_a), attachments=_attachment(NBSP_A, booking_a))
    other = _legacy(revision, env, _email(booking_b), attachments=_attachment(NBSP_A, booking_b))
    _, _, parsed, _ = _state(env, own)
    [attachment] = parsed["_operations_attachments"]
    assert "customer_provenance_version" not in attachment and NBSP_A in attachment["text_preview"]
    if revision == PRE_MARKER_HEAD:
        [claim] = [c for c in attachment["parsed_data"]["_field_candidates"] if c["field"] == "Customer"]
        assert claim["value"] == SPACE_B and "raw_value" not in claim   # normalized by the old code

    for intake in (own, other):
        _refused(env, lambda: _confirm(env, intake, SPACE_B), "customer_evidence_mismatch")
        _refused(env, lambda: _confirm(env, intake, GLOBEX), "customer_evidence_mismatch")
    assert not _offered(env, other)
    _refused(env, lambda: _update(env, other, load_b), "customer_mismatch")
    # The older code routed no load for a label-less email; whatever it
    # stored, a match is offered only when the command would accept it.
    matched, _, _, actions = _state(env, own)
    assert ("update_existing_load" in actions) == (matched == load_a)
    assert _update(env, own, load_a).status_code == 200


@HISTORICAL
def test_f2_unreliable_email_label_cannot_override_the_document(env, revision):
    """The historical email says "Harbor Logistics" (normalized); the
    document says "Harbor<NBSP>Logistics". The email label neither
    downgrades nor overrides the document claim."""
    for name in (NBSP_A, SPACE_B):
        env.customer(name)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    load_b = env.load(_booking(), SPACE_B, "TGHU8765432")
    intake = _legacy(revision, env, _email(booking, SPACE_B), attachments=_attachment(NBSP_A, booking))
    _refused(env, lambda: _confirm(env, intake, SPACE_B), "customer_evidence_mismatch")
    _refused(env, lambda: _update(env, intake, load_b), "customer_mismatch")
    assert _offered(env, intake)
    assert _update(env, intake, load_a).status_code == 200


@HISTORICAL
def test_f2_conflicting_email_and_document_identities_fail_closed(env, revision):
    for name in (NBSP_A, GLOBEX):
        env.customer(name)
    booking = _booking()
    load_g = env.load(booking, GLOBEX)
    intake = _legacy(revision, env, _email(booking, GLOBEX), attachments=_attachment(NBSP_A, booking))
    assert not {"update_existing_load", "create_load"} & set(_state(env, intake)[3])
    for call in (lambda: _update(env, intake, load_g), lambda: _link(env, intake, load_g),
                 lambda: _confirm(env, intake, GLOBEX), lambda: _confirm(env, intake, NBSP_A)):
        _refused(env, call, "conflicting_customer")


def test_f2_unverifiable_historical_document_only_constrains_confirmation(env):
    """The label lies beyond the persisted source text, so the old
    normalized candidate cannot be revalidated: it never authorizes, but it
    limits confirmation to the records it could be."""
    for name in (NBSP_A, SPACE_B, GLOBEX):
        env.customer(name)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    filler = "Terms and conditions apply to every movement.\n" * 45      # > 1,800 characters
    document = [("delivery_order.txt",
                 f"DELIVERY ORDER\n{filler}Customer: {NBSP_A}\nBooking Number: {booking}\n".encode(),
                 "text/plain")]
    intake = _legacy(PRE_MARKER_HEAD, env, _email(booking), attachments=document)
    _, _, parsed, _ = _state(env, intake)
    assert NBSP_A not in parsed["_operations_attachments"][0]["text_preview"]
    _refused(env, lambda: _update(env, intake, load_a), "customer_provenance_unverified")
    _refused(env, lambda: _confirm(env, intake, GLOBEX), "customer_evidence_mismatch")
    assert _confirm(env, intake, NBSP_A).status_code == 200
    assert _update(env, intake, load_a).status_code == 200


def test_f2_current_attachment_only_and_same_customer_workflows(env):
    for name in (NBSP_A, SPACE_B):
        env.customer(name)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    attachment_only = ingest_mime(env.engine, _email(booking), attachments=_attachment(NBSP_A, booking))
    same_customer = ingest_mime(env.engine, _email(booking, NBSP_A), attachments=_attachment(NBSP_A, booking))
    _, _, parsed, _ = _state(env, attachment_only)
    assert parsed["_operations_attachments"][0]["customer_provenance_version"] == 2
    for intake in (attachment_only, same_customer):
        _refused(env, lambda: _confirm(env, intake, SPACE_B), "customer_evidence_mismatch")
        assert _offered(env, intake)
        assert _update(env, intake, load_a).status_code == 200
