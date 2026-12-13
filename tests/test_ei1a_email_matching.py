"""Synthetic baseline reproductions and reconstruction checks."""
from unittest.mock import Mock

import pandas as pd
import pytest

from application.exceptions import ConflictError
from application.work_items.email_matching import require_email_load_match
from services import load_matching_service as matching
from services import order_intake
from services.email_parser import parse_email_text

CUSTOMER = "Synthetic Shipper"
BOOKING = "QA-BOOK-123"
PARSED = {"Customer": CUSTOMER, "Booking Number": BOOKING}
TOKENS = {"booking_number": BOOKING}


@pytest.mark.parametrize("ids", [(1, 2), (2, 1)])
def test_equal_exact_bookings_require_disambiguation(monkeypatch, ids):
    monkeypatch.setattr(matching, "read_df", lambda *args: pd.DataFrame([
        {"id": id_, "booking_number": BOOKING, "customer": CUSTOMER} for id_ in ids
    ]))
    result = matching.resolve_load_match(TOKENS, PARSED)
    assert result.outcome == "ambiguous"
    assert result.load_id is None


def test_lookup_uses_exact_binding_and_checks_customer(monkeypatch):
    lookup = Mock(return_value=pd.DataFrame([
        {"id": 3, "booking_number": "PREFIX-" + BOOKING, "customer": "Other Shipper"}
    ]))
    monkeypatch.setattr(matching, "read_df", lookup)
    assert matching.resolve_load_match(TOKENS, PARSED).outcome == "customer_mismatch"
    sql, parameters = lookup.call_args.args
    assert "upper(btrim(booking_number)) = :booking_number" in sql
    assert parameters["booking_number"] == BOOKING
    assert "like" not in sql.lower()


def test_lookup_failure_is_not_an_empty_result(monkeypatch):
    lookup = Mock(return_value=pd.DataFrame())
    monkeypatch.setattr(matching, "read_df", lookup)
    assert matching.resolve_load_match(TOKENS, PARSED).outcome == "no_match"
    lookup.side_effect = RuntimeError("synthetic lookup unavailable")
    assert matching.resolve_load_match(TOKENS, PARSED).outcome == "lookup_unavailable"


def test_conflicting_booking_labels_remain_visible_to_matcher(monkeypatch):
    lookup = Mock()
    monkeypatch.setattr(matching, "read_df", lookup)
    body = "Booking Number: QA-BOOK-123\nBooking Number: QA-BOOK-456"
    parsed = parse_email_text("Booking details", body)
    candidates = {item["value"] for item in parsed["_field_candidates"]
                  if item["field"] == "Booking Number" and item["valid"]}
    assert {BOOKING, "QA-BOOK-456"} <= candidates
    assert matching.resolve_load_match(TOKENS, parsed, body=body).outcome == "conflicting_identifiers"
    lookup.assert_not_called()


def _connection(rows):
    conn = Mock()
    intake = {"source": "operations_email", "source_subject": "", "raw_text": "", "parsed_data": PARSED}
    origin = Mock()
    origin.mappings.return_value.first.return_value = intake
    conn.execute.side_effect = rows(origin)
    return conn


def test_document_or_inbox_create_cannot_write_during_lookup_outage(monkeypatch):
    def rows(origin):
        existing = Mock()  # no slotless single-load row
        existing.scalar_one_or_none.return_value = None
        children = Mock()  # no child movements for this intake
        children.scalar_one_or_none.return_value = None
        lock = Mock()  # intake row lock taken before the retry lookup
        return [lock, existing, children, origin, RuntimeError("synthetic lookup unavailable")]

    conn = _connection(rows)
    writer = Mock()
    monkeypatch.setattr(order_intake, "DispatchDatabaseClient", writer)
    with pytest.raises(ConflictError, match="lookup_unavailable"):
        order_intake.create_load_from_intake_with_status(1, PARSED, conn=conn)
    writer.assert_not_called()


def test_update_requires_exact_persisted_match(monkeypatch):
    # Load ownership is resolved against the customer master in PostgreSQL
    # (covered by tests/integration/.../test_ei1a_customer_ownership.py);
    # here both sides resolve to the same master record so this test stays
    # focused on the exact persisted target match.
    from repositories import customer_confirmation_repo

    monkeypatch.setattr(customer_confirmation_repo, "load_customer_ownership",
                        lambda conn, load_id, lock=True: ("resolved", 1, CUSTOMER))
    monkeypatch.setattr(customer_confirmation_repo, "resolve_customer_id", lambda conn, name: ("resolved", 1))
    monkeypatch.setattr(customer_confirmation_repo, "lock_customer_master_shared", lambda conn, wait_seconds=None: None)
    monkeypatch.setattr(customer_confirmation_repo, "require_customer_master_guard", lambda conn, wait_seconds=None: None)
    monkeypatch.setattr(customer_confirmation_repo, "get_customer",
                        lambda conn, customer_id: {"id": 1, "company_name": CUSTOMER})

    def rows(origin):
        lookup = Mock()
        lookup.mappings.return_value.all.return_value = [
            {"id": 7, "booking_number": BOOKING, "customer": CUSTOMER}
        ]
        return [origin, lookup]

    require_email_load_match(_connection(rows), 1, load_id=7)
    with pytest.raises(ConflictError, match="unique_match"):
        require_email_load_match(_connection(rows), 1, load_id=8)


@pytest.mark.parametrize(
    ("tokens", "parsed", "expected"),
    [
        ({}, {}, "insufficient_evidence"),
        (TOKENS, {}, "unresolved_customer"),
        (TOKENS, PARSED, "unique_match"),
        ({**TOKENS, "reference_number": "QA-OTHER"}, PARSED, "conflicting_identifiers"),
    ],
)
def test_matching_outcomes_remain_distinct(monkeypatch, tokens, parsed, expected):
    monkeypatch.setattr(matching, "read_df", lambda *args: pd.DataFrame([
        {"id": 7, "booking_number": BOOKING, "customer": CUSTOMER, "reference_number": "QA-ORIGINAL"}
    ]))
    result = matching.resolve_load_match(tokens, parsed)
    assert result.outcome == expected
    assert result.load_id == (7 if expected == "unique_match" else None)
