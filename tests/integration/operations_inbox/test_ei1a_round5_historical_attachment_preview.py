"""EI-1A review round 5, F2: historical attachment evidence is only as
complete as the source text persisted with it.

Attachments saved by earlier revisions keep their normalized candidates and
text_preview, the first 1,800 characters of the attachment text. A preview
shorter than that is the complete text and may revalidate the document's
customer. A preview of exactly 1,800 characters may be partial: it can hide
a conflicting claim or cut a label at the boundary, so it never proves the
document's identity; the attachment's claims stay unverified and only limit
confirmation. Attachments saved by the current code are parsed in full and
carry customer_provenance_version.

Genuine MIME ingestion with the actual older code (legacy_ingest) and the
current code (mime_ingest), into the same disposable database. Refusals are
checked against complete snapshots. Synthetic data only.
"""
import os

import pytest

from tests.integration.operations_inbox.harness import require_scratch_database_url
from tests.integration.operations_inbox.legacy_ingest import ROUND_1_HEAD, ingest_mime_at, remove_worktrees
from tests.integration.operations_inbox.mime_ingest import ingest_mime
from tests.integration.operations_inbox.test_ei1a_customer_identity import _booking, env  # noqa: F401
from tests.integration.operations_inbox.test_ei1a_provenance_attachments_routing import _email, _refused, _state, _update
from tests.integration.operations_inbox.harness import protected_confirmation

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

PRE_MARKER_HEAD = "8f8cc42ec9848804e80156498a73a678bdd28406"
HISTORICAL = pytest.mark.parametrize("revision", [PRE_MARKER_HEAD, ROUND_1_HEAD], ids=["pre-marker", "round-1"])
PREVIEW = 1800

NBSP_A, SPACE_B, GLOBEX = "Harbor Logistics", "Harbor Logistics", "Globex Freight"
FILLER_LINE = "Terms and conditions apply to every movement.\n"


@pytest.fixture(scope="module", autouse=True)
def _cleanup_worktrees():
    yield
    remove_worktrees()


def _document(text):
    return [("delivery_order.txt", text.encode("utf-8"), "text/plain")]


def _filler(length):
    """``length`` characters of filler ending in a newline, so whatever
    follows starts its own line."""
    return (FILLER_LINE * (length // len(FILLER_LINE) + 1))[:length - 1] + "\n"


def _beyond_preview(head, tail):
    """``head`` inside the preview, ``tail`` starting after it."""
    return head + _filler(PREVIEW + 100 - len(head)) + "\n" + tail


def _customers(env):
    for name in (NBSP_A, SPACE_B, GLOBEX):
        env.customer(name)


def _legacy(revision, env, body, document):
    return ingest_mime_at(revision, env.engine, require_scratch_database_url(), body, attachments=_document(document))


def _preview(env, intake):
    return _state(env, intake)[2]["_operations_attachments"][0]["text_preview"]


def _offered(env, intake):
    return "update_existing_load" in _state(env, intake)[3]


@HISTORICAL
@pytest.mark.parametrize("beyond", [GLOBEX, SPACE_B], ids=["other-customer", "same-normalized-spelling"])
def test_conflicting_claim_beyond_the_preview_is_never_discarded(env, revision, beyond):
    """The second claim lies beyond the preview. "Harbor Logistics" (the
    regular-space customer) normalizes like the preview's NBSP claim, so a
    preview revalidation keyed by normalized spelling used to discard it."""
    _customers(env)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    document = _beyond_preview(f"DELIVERY ORDER\nCustomer: {NBSP_A}\nBooking Number: {booking}\n",
                               f"Customer: {beyond}\n")
    intake = _legacy(revision, env, _email(booking), document)
    assert f"Customer: {beyond}" not in _preview(env, intake) and len(_preview(env, intake)) == PREVIEW
    assert not _offered(env, intake)
    _refused(env, lambda: _update(env, intake, load_a), "requires review")   # never authorized
    _refused(env, lambda: env.post(intake, "link-load", {"load_id": load_a}), "requires review")


@HISTORICAL
def test_label_cut_at_the_preview_boundary_cannot_establish_authority(env, revision):
    cut_name = "Harbor Log"                     # what the preview keeps of the label
    for name in (NBSP_A, cut_name):
        env.customer(name)
    booking = _booking()
    load_cut = env.load(booking, cut_name)
    label = f"Customer: {NBSP_A}\n"
    kept = len(f"Customer: {cut_name}")
    head = "DELIVERY ORDER\n"
    document = head + _filler(PREVIEW - kept - len(head)) + label + f"Booking Number: {booking}\n"
    assert len(head + _filler(PREVIEW - kept - len(head))) + kept == PREVIEW
    intake = _legacy(revision, env, _email(booking), document)
    assert _preview(env, intake).endswith(f"Customer: {cut_name}")
    assert not _offered(env, intake)
    _refused(env, lambda: _update(env, intake, load_cut), "requires review")
    _refused(env, lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, cut_name)), "customer_evidence_mismatch")


@HISTORICAL
def test_partial_preview_requires_confirmation_limited_to_the_claim(env, revision):
    """One claim, inside a partial preview: still not proof of the complete
    document. Confirmation is required and limited to records the claim
    could be; then the workflow continues."""
    _customers(env)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    document = _beyond_preview(f"DELIVERY ORDER\nCustomer: {NBSP_A}\nBooking Number: {booking}\n", "End.\n")
    intake = _legacy(revision, env, _email(booking), document)
    _refused(env, lambda: _update(env, intake, load_a), "customer_provenance_unverified")
    _refused(env, lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, GLOBEX)), "customer_evidence_mismatch")
    assert env.post(intake, "confirm-customer", protected_confirmation(intake, NBSP_A)).status_code == 200
    assert _update(env, intake, load_a).status_code == 200


@HISTORICAL
def test_complete_historical_preview_keeps_its_workflow(env, revision):
    _customers(env)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    load_b = env.load(_booking(), SPACE_B, "TGHU8765432")
    intake = _legacy(revision, env, _email(booking),
                     f"DELIVERY ORDER\nCustomer: {NBSP_A}\nBooking Number: {booking}\n")
    assert len(_preview(env, intake)) < PREVIEW
    _refused(env, lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, SPACE_B)), "customer_evidence_mismatch")
    _refused(env, lambda: _update(env, intake, load_b), "customer_mismatch")
    assert _update(env, intake, load_a).status_code == 200


def test_current_long_attachment_is_parsed_in_full(env):
    _customers(env)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    same = ingest_mime(env.engine, _email(booking), attachments=_document(_beyond_preview(
        f"DELIVERY ORDER\nCustomer: {NBSP_A}\nBooking Number: {booking}\n", f"Customer: {NBSP_A}\n")))
    conflicting = ingest_mime(env.engine, _email(booking), attachments=_document(_beyond_preview(
        f"DELIVERY ORDER\nCustomer: {NBSP_A}\nBooking Number: {booking}\n", f"Customer: {GLOBEX}\n")))
    assert _update(env, same, load_a).status_code == 200
    assert not _offered(env, conflicting)
    for call in (lambda: _update(env, conflicting, load_a),
                 lambda: env.post(conflicting, "confirm-customer", protected_confirmation(conflicting, NBSP_A))):
        _refused(env, call, "conflicting_customer")


# --- Round 6: completeness judged on the stored preview, untrimmed ----------

def _boundary_document(booking, last, tail):
    """A document whose first 1,800 characters end with ``last`` (newline,
    space or a letter), followed by ``tail``."""
    head = f"DELIVERY ORDER\nCustomer: {NBSP_A}\nBooking Number: {booking}\n"
    body = _filler(PREVIEW - len(head))[:-1]                      # 1,799 characters so far
    return head + body + last + tail


@HISTORICAL
@pytest.mark.parametrize("last", ["\n", " "], ids=["newline", "space"])
def test_full_length_preview_ending_in_whitespace_is_still_partial(env, revision, last):
    """The stored preview is exactly 1,800 characters and ends in whitespace.
    Trimming it first used to make it look complete (1,799): the claim
    beyond it was discarded and the update authorized."""
    _customers(env)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    beyond = _legacy(revision, env, _email(booking),
                     _boundary_document(booking, last, f"\nCustomer: {SPACE_B}\nEnd.\n"))
    single = _legacy(revision, env, _email(booking), _boundary_document(booking, last, "\nEnd.\n"))
    for intake in (beyond, single):
        preview = _preview(env, intake)
        assert len(preview) == PREVIEW and preview.endswith(last)
        assert not _offered(env, intake)
        _refused(env, lambda: _update(env, intake, load_a), "customer_provenance_unverified")
        _refused(env, lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, GLOBEX)), "customer_evidence_mismatch")
    assert env.post(single, "confirm-customer", protected_confirmation(single, NBSP_A)).status_code == 200
    assert _update(env, single, load_a).status_code == 200


@HISTORICAL
def test_preview_one_character_short_is_complete(env, revision):
    """1,799 characters: the whole document. Revalidation keeps the
    historical workflow."""
    _customers(env)
    booking = _booking()
    load_a = env.load(booking, NBSP_A)
    head = f"DELIVERY ORDER\nCustomer: {NBSP_A}\nBooking Number: {booking}\n"
    document = head + _filler(PREVIEW - 1 - len(head))[:-1] + "."
    intake = _legacy(revision, env, _email(booking), document)
    assert len(_preview(env, intake)) == PREVIEW - 1
    _refused(env, lambda: env.post(intake, "confirm-customer", protected_confirmation(intake, SPACE_B)), "customer_evidence_mismatch")
    assert _update(env, intake, load_a).status_code == 200
