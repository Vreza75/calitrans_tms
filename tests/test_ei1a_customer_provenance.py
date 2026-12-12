"""EI-1A review round 3: the customer-provenance contract (no database)."""
import pytest

from services.email_parser import extract_latest_email_body, latest_message_raw_text
from services.load_matching_service import (
    CUSTOMER_PROVENANCE_VERSION,
    customer_evidence,
    evidence_provenance,
)

NBSP_A = "Harbor Logistics"


@pytest.mark.parametrize("parsed, expected", [
    ({"_customer_raw_evidence": [], "_customer_provenance_version": CUSTOMER_PROVENANCE_VERSION}, "raw"),
    ({"_customer_raw_evidence_equivalent": True, "_customer_provenance_version": 2}, "raw"),
    ({"_customer_raw_evidence": []}, "legacy"),                              # earlier revisions
    ({"_customer_raw_evidence_equivalent": True}, "legacy"),
    ({"_customer_raw_evidence": [], "_customer_provenance_version": 1}, "legacy"),
    ({"_customer_raw_evidence": [], "_customer_provenance_version": "garbage"}, "legacy"),
    ({"_customer_raw_evidence_unavailable": True}, "unavailable"),
    ({"_customer_raw_evidence_unavailable": True, "_customer_provenance_version": 2}, "unavailable"),
    ({}, "normalized_only"),
])
def test_markers_count_only_under_the_current_contract_version(parsed, expected):
    assert evidence_provenance(parsed) == expected


def _label(value, source, raw=None):
    candidate = {"field": "Customer", "value": value, "source": source, "valid": True,
                 "method": "document_label" if source == "document" else "customer_label"}
    if raw:
        candidate["raw_value"] = raw
    return candidate


def _attachment(*candidates, version=CUSTOMER_PROVENANCE_VERSION, preview=None):
    attachment = {"parsed_data": {"_field_candidates": list(candidates)}}
    if version is not None:
        attachment["customer_provenance_version"] = version
    if preview is not None:
        attachment["text_preview"] = preview
    return [attachment]


def test_downgraded_email_keeps_document_labels_as_evidence():
    parsed = {"_customer_raw_evidence_unavailable": True, "_customer_provenance_version": 2,
              "_operations_attachments": _attachment(_label("Harbor Logistics", "document", NBSP_A))}
    evidence = customer_evidence(parsed, [_label("Harbor Logistics", "email_body")], has_text=True)
    assert evidence.status == "verified"
    # Each source keeps its own provenance: the document label (raw spelling
    # kept) stays beside the unreliable email label, never replaced by it.
    assert evidence.document_labels == ((NBSP_A, "Harbor Logistics"),)
    assert evidence.email_labels == (("Harbor Logistics", "Harbor Logistics"),)


def test_downgraded_email_without_document_is_weak_but_keeps_its_labels():
    parsed = {"_customer_raw_evidence_unavailable": True, "_customer_provenance_version": 2}
    evidence = customer_evidence(parsed, [_label("Harbor Logistics", "email_body")], has_text=True)
    assert (evidence.status, evidence.provenance) == ("weak", "unavailable")
    assert evidence.verified_labels == (("Harbor Logistics", "Harbor Logistics"),)


def test_downgraded_email_contradicting_a_document_conflicts():
    parsed = {"_customer_raw_evidence_unavailable": True,
              "_operations_attachments": _attachment(_label("Globex Freight", "document"))}
    evidence = customer_evidence(parsed, [_label("Harbor Logistics", "email_body")], has_text=True)
    assert evidence.status == "conflicting"


@pytest.mark.parametrize("tail", ["​", "​\n", "\n​\n​"])
def test_lines_of_only_zero_width_space_keep_raw_alignment(tail):
    body = f"Please update.\nCustomer: {NBSP_A}\nBooking Number: GCR-AB123\n{tail}"
    raw = latest_message_raw_text(body)
    assert raw is not None and NBSP_A in raw
    latest = extract_latest_email_body(body, include_signature=False)
    assert [line.strip() for line in raw.replace(" ", " ").splitlines()] == \
           [line.strip() for line in latest.splitlines()]


# --- Round 4: per-source provenance and per-attachment revalidation ---------

def test_legacy_attachment_is_revalidated_against_its_source_text():
    """Earlier revisions stored normalized document candidates with no
    raw_value; the persisted text_preview restores the original spelling."""
    legacy = _attachment(_label("Harbor Logistics", "document"), version=None,
                         preview=f"DELIVERY ORDER\nCustomer: {NBSP_A}\nBooking Number: GCR-AB123\n")
    evidence = customer_evidence({"_operations_attachments": legacy}, [], has_text=True)
    assert evidence.document_labels == ((NBSP_A, "Harbor Logistics"),)
    assert evidence.unverified_document_labels == ()


def test_legacy_attachment_without_source_text_is_unverified():
    legacy = _attachment(_label("Harbor Logistics", "document"), version=None)
    evidence = customer_evidence({"_operations_attachments": legacy}, [], has_text=True)
    assert evidence.document_labels == ()
    assert evidence.unverified_document_labels == (("Harbor Logistics", "Harbor Logistics"),)


def test_legacy_candidate_the_source_text_does_not_cover_stays_unverified():
    legacy = _attachment(_label("Globex Freight", "document"), version=None,
                         preview="DELIVERY ORDER\nBooking Number: GCR-AB123\n")
    evidence = customer_evidence({"_operations_attachments": legacy}, [], has_text=True)
    assert evidence.document_labels == ()
    assert evidence.unverified_document_labels == (("Globex Freight", "Globex Freight"),)


def test_unreliable_email_labels_and_trusted_documents_stay_apart():
    parsed = {"_customer_raw_evidence": [_label("Harbor Logistics", "email_body")],  # legacy marker
              "_operations_attachments": _attachment(_label("Harbor Logistics", "document", NBSP_A))}
    evidence = customer_evidence(parsed, [_label("Harbor Logistics", "email_body")], has_text=True)
    assert (evidence.status, evidence.provenance) == ("verified", "legacy")
    assert evidence.document_labels == ((NBSP_A, "Harbor Logistics"),)
    assert evidence.email_labels == (("Harbor Logistics", "Harbor Logistics"),)


# --- Round 5: only a complete preview revalidates a historical attachment ----

def test_full_length_preview_is_partial_and_never_revalidates():
    from services.load_matching_service import ATTACHMENT_PREVIEW_CHARS

    head = f"DELIVERY ORDER\nCustomer: {NBSP_A}\n"
    preview = head + "x" * (ATTACHMENT_PREVIEW_CHARS - len(head))
    legacy = _attachment(_label("Harbor Logistics", "document"), _label("Harbor Logistics", "document"),
                         version=None, preview=preview)
    evidence = customer_evidence({"_operations_attachments": legacy}, [], has_text=True)
    assert evidence.document_labels == ()                       # nothing read from the partial preview
    assert evidence.unverified_document_labels == (("Harbor Logistics", "Harbor Logistics"),)


def test_preview_one_character_short_of_the_limit_is_complete():
    from services.load_matching_service import ATTACHMENT_PREVIEW_CHARS

    head = f"DELIVERY ORDER\nCustomer: {NBSP_A}\n"
    preview = head + "x" * (ATTACHMENT_PREVIEW_CHARS - 1 - len(head))
    legacy = _attachment(_label("Harbor Logistics", "document"), version=None, preview=preview)
    evidence = customer_evidence({"_operations_attachments": legacy}, [], has_text=True)
    assert evidence.document_labels == ((NBSP_A, "Harbor Logistics"),)
