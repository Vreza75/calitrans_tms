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


def _attachment(*candidates):
    return [{"parsed_data": {"_field_candidates": list(candidates)}}]


def test_downgraded_email_keeps_document_labels_as_evidence():
    parsed = {"_customer_raw_evidence_unavailable": True, "_customer_provenance_version": 2,
              "_operations_attachments": _attachment(_label("Harbor Logistics", "document", NBSP_A))}
    evidence = customer_evidence(parsed, [_label("Harbor Logistics", "email_body")], has_text=True)
    assert evidence.status == "verified"
    assert evidence.verified_labels == ((NBSP_A, "Harbor Logistics"),)  # document only, raw spelling kept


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
