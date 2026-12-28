"""PR #29 review remediation: P2-01 customer evidence and P2-02 concurrent
identical creation, against a disposable PostgreSQL database."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
import time
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from services.load_matching_service import record_customer_provenance

from application.auth.models import Role
from tests.auth_support import human_actor
from application.exceptions import ConflictError
from db_client import get_engine
from tests.integration.operations_inbox.harness import (
    ensure_app_user,
    require_scratch_database_url,
    reset_scratch_data,
    reset_scratch_schema,
    scratch_database,
)
from tests.integration.operations_inbox.harness import protected_confirmation_kwargs

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

DISPATCHER = human_actor("ei1a-remediation@example.invalid", Role.DISPATCHER)
LOAD_CUSTOMER = "Gulf Coast Retail Distribution"
_TABLES = ("loads", "status_events", "order_intake", "order_intake_drafts",
           "documents", "load_communications", "domain_events")


@pytest.fixture
def engine():
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    reset_scratch_data(url)  # each test owns its synthetic rows
    with scratch_database(url):
        engine = get_engine(url)
        ensure_app_user(engine, DISPATCHER.actor, "dispatcher")
        ensure_app_user(engine, "acct@example.invalid", "accounting")  # LC-01B.1
        with engine.begin() as conn:
            conn.execute(text("insert into customers (company_name) values (:name) on conflict do nothing"),
                         [{"name": name} for name in (LOAD_CUSTOMER, "Another Shipper LLC")])
        yield engine


def snapshot(engine):
    with engine.connect() as conn:
        return {t: conn.execute(text(f"select to_jsonb(r) from {t} r order by r.id")).scalars().all() for t in _TABLES}


def _email_intake(engine, subject, body, parsed, request_type="Booking Update"):
    # A current-code email record: the provenance markers ingestion writes.
    parsed = dict(parsed)
    record_customer_provenance(parsed, subject, body)
    with engine.begin() as conn:
        return conn.execute(text("""
            insert into order_intake (source, source_subject, raw_text, parsed_data, intake_status, request_type)
            values ('operations_email', :s, :b, cast(:p as jsonb), 'Synced', :t) returning id
        """), {"s": subject, "b": body, "p": json.dumps(parsed, default=str), "t": request_type}).scalar_one()


def _load(engine, booking, container, customer=LOAD_CUSTOMER):
    with engine.begin() as conn:
        return conn.execute(text("""
            insert into loads (booking_number, container_number, customer, status)
            values (:b, :c, :cu, 'Booking Verified') returning id
        """), {"b": booking, "c": container, "cu": customer}).scalar_one()


# --- P2-02: overlapping identical create requests ---

def _new_booking(engine):
    booking = f"EI-CC-{uuid4().hex[:6].upper()}"
    parsed = {"Customer": "Synthetic EI Shipper", "Booking Number": booking, "TYPE": "Import"}
    body = f"New booking\nBooking Number: {booking}\nCustomer: Synthetic EI Shipper\n"
    return _email_intake(engine, f"New Booking {booking}", body, parsed, "New Booking"), parsed, body


def _hold_first_insert(engine, seconds=1.5):
    """Keep the first request's transaction open right after its load insert
    so the overlapping request passes every pre-lock check before it commits."""
    state = {"held": False}
    lock = threading.Lock()

    def after(_conn, _cursor, statement, *_args):
        if statement.lstrip().lower().startswith("insert into loads"):
            with lock:
                first = not state["held"]
                state["held"] = True
            if first:
                time.sleep(seconds)
    event.listen(engine, "after_cursor_execute", after)
    return lambda: event.remove(engine, "after_cursor_execute", after)


def test_overlapping_identical_creates_return_one_load_without_duplicate_effects(engine):
    from application.loads.commands import create_load_from_work_item

    with engine.connect() as conn:  # domain_events is not in the harness reset set
        first_event = conn.execute(text("select coalesce(max(id), 0) from domain_events")).scalar_one()
    intake, parsed, body = _new_booking(engine)
    barrier = threading.Barrier(2)

    def create():
        barrier.wait()
        return create_load_from_work_item(intake, parsed, actor=DISPATCHER, subject=f"New Booking {parsed['Booking Number']}",
                                          body=body, request_type="New Booking")

    release = _hold_first_insert(engine)
    try:
        with ThreadPoolExecutor(2) as pool:
            results = [f.result() for f in [pool.submit(create), pool.submit(create)]]
    finally:
        release()
    assert results[0].load_id == results[1].load_id
    load_id = results[0].load_id
    with engine.connect() as conn:
        loads = conn.execute(text("select id, source_movement_slot from loads where source_intake_id=:i"), {"i": intake}).all()
        events = conn.execute(text("select count(*) from status_events where load_id=:l"), {"l": load_id}).scalar_one()
        comms = conn.execute(text("select count(*) from load_communications where intake_id=:i"), {"i": intake}).scalar_one()
        intake_row = conn.execute(text("select linked_load_id, review_status from order_intake where id=:i"),
                                  {"i": intake}).mappings().one()
    assert loads == [(load_id, None)]
    assert events == 1 and comms == 1
    assert intake_row["linked_load_id"] == load_id and intake_row["review_status"] == "Order Created"

    # Domain/audit events: identical to one sequential create, no duplicates.
    control, control_parsed, control_body = _new_booking(engine)
    control_load = create_load_from_work_item(control, control_parsed, actor=DISPATCHER, body=control_body,
                                              request_type="New Booking").load_id

    def domain_events(load, intake_id):
        with engine.connect() as conn:
            return sorted(conn.execute(text("""
                select event_type, aggregate_type from domain_events
                where id > :first and ((aggregate_type = 'load' and aggregate_id = :l)
                   or (aggregate_type = 'order_intake_item' and aggregate_id = :i))
            """), {"first": first_event, "l": str(load), "i": str(intake_id)}).all())
    assert domain_events(load_id, intake) == domain_events(control_load, control)


def test_different_intake_duplicate_of_created_booking_is_still_rejected(engine):
    from application.loads.commands import create_load_from_work_item

    intake, parsed, body = _new_booking(engine)
    create_load_from_work_item(intake, parsed, actor=DISPATCHER, body=body)
    other = _email_intake(engine, "New Booking again", body, parsed, "New Booking")
    before = snapshot(engine)
    with pytest.raises(ConflictError, match="unique_match"):
        create_load_from_work_item(other, parsed, actor=DISPATCHER, body=body)
    assert snapshot(engine) == before


def test_unauthorized_overlapping_create_writes_nothing(engine):
    from application.exceptions import AuthorizationError
    from application.loads.commands import create_load_from_work_item

    intake, parsed, body = _new_booking(engine)
    before = snapshot(engine)
    with pytest.raises(AuthorizationError):
        create_load_from_work_item(intake, parsed, actor=human_actor("acct@example.invalid", Role.ACCOUNTING),
                                   body=body)
    assert snapshot(engine) == before


# --- P2-01: customer evidence provenance ---

CASE_008_SUBJECT = "Delivery Date Change - GCR-IMP-260801"
CASE_008_SENDER = "Elena Martinez <elena.martinez@example.com>"
CASE_008_BODY = """Hello Dispatch,

Please change the delivery date for the following import order.

Booking Number: GCR-IMP-260801
Container Number: MSCU1234567

New Delivery Date: August 6, 2026

Thank you,
Elena Martinez
"""


def _classify(subject, body, sender):
    from services.email_parser import parse_email_text
    from services.operations_inbox_service import build_operations_email_classification

    parsed = parse_email_text(subject, body, sender)
    return parsed, build_operations_email_classification(subject, body, parsed)


def test_weak_sender_customer_routes_to_corroborated_existing_load(engine):
    load_id = _load(engine, "GCR-IMP-260801", "MSCU1234567")
    parsed, classification = _classify(CASE_008_SUBJECT, CASE_008_BODY, CASE_008_SENDER)
    assert parsed["Customer"] == "Example"  # sender-domain derived, not verified
    assert classification["load_match_outcome"] == "unverified_customer"
    assert classification["matched_load_id"] == load_id


def test_weak_sender_customer_with_booking_only_does_not_route(engine):
    _load(engine, "GCR-IMP-260801", "MSCU1234567")
    body = CASE_008_BODY.replace("Container Number: MSCU1234567\n", "")
    _, classification = _classify(CASE_008_SUBJECT, body, CASE_008_SENDER)
    assert classification["load_match_outcome"] == "unverified_customer"
    assert classification["matched_load_id"] is None


def test_weak_sender_customer_never_chooses_between_customers(engine):
    _load(engine, "GCR-IMP-260801", "MSCU1234567")
    _load(engine, "GCR-IMP-260801", "MSCU1234567", customer="Another Shipper LLC")
    _, classification = _classify(CASE_008_SUBJECT, CASE_008_BODY, CASE_008_SENDER)
    assert classification["load_match_outcome"] == "ambiguous"
    assert classification["matched_load_id"] is None


def test_verified_labeled_customer_of_another_company_is_not_matched(engine):
    _load(engine, "GCR-IMP-260801", "MSCU1234567")
    body = CASE_008_BODY.replace("Booking Number:", "Customer: Harbor Freight Imports\nBooking Number:")
    parsed, classification = _classify(CASE_008_SUBJECT, body, CASE_008_SENDER)
    assert parsed["Customer"] == "Harbor Freight Imports"
    assert classification["load_match_outcome"] == "customer_mismatch"
    assert classification["matched_load_id"] is None


def test_verified_labeled_customer_of_the_load_is_a_unique_match(engine):
    load_id = _load(engine, "GCR-IMP-260801", "MSCU1234567")
    body = CASE_008_BODY.replace("Booking Number:", f"Customer: {LOAD_CUSTOMER}\nBooking Number:")
    _, classification = _classify(CASE_008_SUBJECT, body, CASE_008_SENDER)
    assert classification["load_match_outcome"] == "unique_match"
    assert classification["matched_load_id"] == load_id


def test_weak_customer_conflicting_labels_and_outage_still_abstain(engine):
    _load(engine, "GCR-IMP-260801", "MSCU1234567")
    body = CASE_008_BODY.replace("Booking Number: GCR-IMP-260801\n",
                                 "Booking Number: GCR-IMP-260801\nBooking Number: GCR-IMP-260802\n")
    _, classification = _classify(CASE_008_SUBJECT, body, CASE_008_SENDER)
    assert classification["load_match_outcome"] == "conflicting_identifiers"
    assert classification["matched_load_id"] is None

    def fail(_conn, _cursor, statement, *_args):
        if "from loads where upper(btrim(booking_number))" in statement:
            raise RuntimeError("synthetic lookup outage")
    event.listen(engine, "before_cursor_execute", fail)
    try:
        _, classification = _classify(CASE_008_SUBJECT, CASE_008_BODY, CASE_008_SENDER)
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert classification["load_match_outcome"] == "lookup_unavailable"
    assert classification["matched_load_id"] is None


def _update(engine, intake, load_id, fields):
    from application.loads.commands import update_load_from_work_item

    from tests.version_support import current_load_revision, current_work_item_revision

    return update_load_from_work_item(intake, load_id, fields, actor=DISPATCHER,
                                      expected_row_revision=current_work_item_revision(engine, intake),
                                      expected_load_row_revision=current_load_revision(engine, load_id))


def test_weak_customer_cannot_authorize_an_existing_load_update(engine):
    load_id = _load(engine, "GCR-IMP-260801", "MSCU1234567")
    parsed, _ = _classify(CASE_008_SUBJECT, CASE_008_BODY, CASE_008_SENDER)
    intake = _email_intake(engine, CASE_008_SUBJECT, CASE_008_BODY, parsed)
    for fields in ({"Delivery Need Date": "2026-08-06"},
                   {"Delivery Need Date": "2026-08-06", "Customer": "Example"}):
        before = snapshot(engine)
        with pytest.raises(ConflictError):
            _update(engine, intake, load_id, fields)
        assert snapshot(engine) == before


def test_server_confirmed_customer_authorizes_only_its_own_load(engine):
    """approved_fields["Customer"] alone authorizes nothing; a server-side
    confirmation scopes the update to the confirmed customer's load."""
    from application.work_items.customer_confirmation import confirm_work_item_customer

    load_id = _load(engine, "GCR-IMP-260801", "MSCU1234567")
    parsed, _ = _classify(CASE_008_SUBJECT, CASE_008_BODY, CASE_008_SENDER)
    intake = _email_intake(engine, CASE_008_SUBJECT, CASE_008_BODY, parsed)
    before = snapshot(engine)
    with pytest.raises(ConflictError, match="customer_unconfirmed"):
        _update(engine, intake, load_id, {"Customer": LOAD_CUSTOMER, "Warehouse": "X"})
    assert snapshot(engine) == before

    confirm_work_item_customer(intake, "Another Shipper LLC", actor=DISPATCHER, **protected_confirmation_kwargs(intake, "Another Shipper LLC"))
    before = snapshot(engine)
    with pytest.raises(ConflictError, match="customer_mismatch"):
        _update(engine, intake, load_id, {"Warehouse": "X"})
    assert snapshot(engine) == before

    confirm_work_item_customer(intake, LOAD_CUSTOMER, actor=DISPATCHER, **protected_confirmation_kwargs(intake, LOAD_CUSTOMER))
    result = _update(engine, intake, load_id, {"Warehouse": "Gulf Coast North DC"})
    assert result.ok
    with engine.connect() as conn:
        assert conn.execute(text("select warehouse from loads where id=:i"), {"i": load_id}).scalar_one() == "Gulf Coast North DC"
