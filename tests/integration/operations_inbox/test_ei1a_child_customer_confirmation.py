"""Child approval reconciled with authoritative customer confirmation.

approve_container_movements' ownership check compared the raw parsed
customer - even a weak sender-derived one - with the confirmed draft, so a
dispatcher-corrected draft customer could never be approved even with a
valid server-side confirmation. These regressions drive the actual
confirm_work_item_customer and approve_container_movements commands against
a disposable PostgreSQL database; every rejection asserts an unchanged
whole-table snapshot.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from application.auth.models import Role
from tests.auth_support import human_actor
from application.exceptions import AuthorizationError, ConflictError
from application.work_items.customer_confirmation import confirm_work_item_customer
from application.work_items.movement_commands import approve_container_movements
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

DISPATCHER = human_actor("ei1a-child-confirm@example.invalid", Role.DISPATCHER)
ACCOUNTING = human_actor("ei1a-child-acct@example.invalid", Role.ACCOUNTING)
SENDER = "Elena Martinez <elena.martinez@example.com>"  # weak sender-derived customer "Example"
DRAFT_CUSTOMER = "Gulf Coast Retail Distribution"
RESOLVER_SQL = "from loads where upper(btrim(booking_number))"
_TABLES = ("loads", "status_events", "order_intake", "order_intake_drafts", "documents",
           "load_communications", "domain_events", "dispatcher_actions")


@pytest.fixture
def engine():
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    reset_scratch_data(url)
    with scratch_database(url):
        engine = get_engine(url)
        ensure_app_user(engine, DISPATCHER.actor, "dispatcher")
        ensure_app_user(engine, ACCOUNTING.actor, "accounting")  # LC-01B.1
        with engine.begin() as conn:
            conn.execute(text("insert into customers (company_name) values (:name) on conflict do nothing"),
                         [{"name": name} for name in (DRAFT_CUSTOMER, "Another Shipper LLC", "Example")])
        yield engine


def snapshot(engine):
    with engine.connect() as conn:
        return {t: conn.execute(text(f"select to_jsonb(r) from {t} r order by r.id")).scalars().all() for t in _TABLES}


class Booking:
    def __init__(self, engine, *, body_extra="", drop_customer=False, quantity=4, draft_customer=DRAFT_CUSTOMER):
        from services.email_parser import parse_email_text

        self.engine = engine
        self.booking = f"GCR-{uuid4().hex[:5].upper()}{uuid4().int % 10}"
        self.quantity = quantity
        self.body = f"New booking for {quantity} containers.\n{body_extra}Booking Number: {self.booking}\n"
        parsed = parse_email_text(f"New Booking {self.booking}", self.body, SENDER)
        if drop_customer:
            parsed.pop("Customer", None)
        self.parsed = parsed
        with engine.begin() as conn:
            self.intake = conn.execute(text("""
                insert into order_intake (source, source_subject, source_sender, raw_text, parsed_data,
                                          intake_status, request_type, conversation_key)
                values ('operations_email', :s, :sender, :b, cast(:p as jsonb), 'Synced', 'New Booking', :k)
                returning id
            """), {"s": f"New Booking {self.booking}", "sender": SENDER, "b": self.body,
                   "p": json.dumps(parsed, default=str), "k": self.booking}).scalar_one()
            conn.execute(text("""
                insert into order_intake_drafts (conversation_key, created_from_intake_id, last_intake_id,
                    container_qty, dispatcher_confirmed_at, customer, booking_number, service_flow, container_size,
                    draft_status, request_stage)
                values (:b, :i, :i, :q, now(), :c, :b, 'Import', '40HC', 'Ready for Order Review',
                        'Dispatcher Confirmed Draft')
            """), {"b": self.booking, "i": self.intake, "q": quantity, "c": draft_customer})

    def confirm(self, customer=DRAFT_CUSTOMER, actor=DISPATCHER):
        return confirm_work_item_customer(self.intake, customer, actor=actor, **protected_confirmation_kwargs(self.intake, customer))

    def approve(self):
        return approve_container_movements(actor=DISPATCHER, intake_id=self.intake,
                                           conversation_key=self.booking, expected_quantity=self.quantity)

    def rejected(self, match):
        before = snapshot(self.engine)
        with pytest.raises(ConflictError, match=match):
            self.approve()
        assert snapshot(self.engine) == before

    def children(self):
        with self.engine.connect() as conn:
            return conn.execute(text("""
                select id, source_intake_id, source_movement_slot, parent_booking_key, container_sequence,
                       container_total, customer
                from loads where source_intake_id = :i order by source_movement_slot
            """), {"i": self.intake}).mappings().all()


def _lookups(engine):
    seen = []

    def spy(_conn, _cursor, statement, *_args):
        if RESOLVER_SQL in statement:
            seen.append(statement)
    event.listen(engine, "before_cursor_execute", spy)
    return seen, lambda: event.remove(engine, "before_cursor_execute", spy)


# --- Positive ---

def test_confirmation_resolves_weak_customer_that_differs_from_the_draft(engine):
    """The documented false rejection: weak "Example" vs confirmed draft."""
    b = Booking(engine, draft_customer=DRAFT_CUSTOMER.lower())
    assert b.parsed["Customer"] == "Example"
    b.confirm()
    result = b.approve()
    rows = b.children()
    assert [r["source_movement_slot"] for r in rows] == [1, 2, 3, 4]
    assert all(r["source_intake_id"] == b.intake and r["parent_booking_key"] == b.booking
               and r["container_sequence"] == r["source_movement_slot"] and r["container_total"] == 4
               and r["customer"] == DRAFT_CUSTOMER for r in rows)
    assert result.load_ids_by_slot == {r["source_movement_slot"]: r["id"] for r in rows}

    lookups, stop = _lookups(engine)
    try:
        before = snapshot(engine)
        retry = b.approve()
    finally:
        stop()
    assert retry.load_ids_by_slot == result.load_ids_by_slot and retry.created_load_ids == ()
    assert snapshot(engine) == before and lookups == []


def test_confirmation_resolves_missing_customer_evidence(engine):
    b = Booking(engine, drop_customer=True)
    b.confirm()
    assert len(b.approve().created_load_ids) == 4


# --- Ownership protection kept ---

def test_weak_customer_differing_from_draft_without_confirmation_is_rejected(engine):
    Booking(engine).rejected("ownership evidence differs")


def test_confirmation_that_disagrees_with_the_draft_is_rejected(engine):
    b = Booking(engine)
    b.confirm("Another Shipper LLC")
    b.rejected("ownership evidence differs")


def test_verified_label_that_disagrees_with_the_draft_is_rejected(engine):
    b = Booking(engine, body_extra="Customer: Harbor Freight Imports\n")
    with pytest.raises(ConflictError, match="customer_evidence_mismatch"):
        b.confirm()
    b.rejected("ownership evidence differs")


@pytest.mark.parametrize("labels", [("Alpha Imports", DRAFT_CUSTOMER), (DRAFT_CUSTOMER, "Alpha Imports")])
def test_contradictory_explicit_customer_labels_remain_blocked(engine, labels):
    b = Booking(engine, body_extra="".join(f"Customer: {value}\n" for value in labels))
    before = snapshot(engine)
    with pytest.raises(ConflictError, match="conflicting_customer"):
        b.confirm()
    assert snapshot(engine) == before
    b.rejected("conflicting_customer")


def test_booking_ownership_still_applies_with_a_valid_confirmation(engine):
    b = Booking(engine)
    b.confirm()
    with engine.begin() as conn:
        conn.execute(text("update order_intake set parsed_data = jsonb_set(parsed_data, '{Booking Number}', "
                          "'\"GCR-OTHER\"') where id=:i"), {"i": b.intake})
    # The evidence changed, so re-confirm first: ownership must still block.
    b.confirm()
    b.rejected("ownership evidence differs")


# --- Stale, unauthorized and forged confirmations ---

def test_stale_confirmation_is_rejected(engine):
    b = Booking(engine)
    b.confirm()
    with engine.begin() as conn:
        conn.execute(text("update order_intake set raw_text = raw_text || 'Please expedite.\n' where id=:i"),
                     {"i": b.intake})
    b.rejected("ownership evidence differs")
    b.confirm()
    assert len(b.approve().created_load_ids) == 4


def test_stale_confirmation_with_matching_weak_customer_is_rejected_as_stale(engine):
    b = Booking(engine, draft_customer="Example")
    b.confirm("Example")
    with engine.begin() as conn:
        conn.execute(text("update order_intake set raw_text = raw_text || 'Please expedite.\n' where id=:i"),
                     {"i": b.intake})
    b.rejected("customer_confirmation_stale")


def test_unauthorized_actor_cannot_confirm_and_approval_stays_blocked(engine):
    b = Booking(engine)
    before = snapshot(engine)
    with pytest.raises(AuthorizationError):
        b.confirm(actor=ACCOUNTING)
    assert snapshot(engine) == before
    b.rejected("ownership evidence differs")


def test_forged_confirmation_rows_are_ignored(engine):
    """Rows not written by the authorized command: wrong role, other intake."""
    from application.work_items.email_matching import evidence_fingerprint
    from repositories import customer_confirmation_repo
    from services.load_matching_service import email_customer_evidence

    b = Booking(engine)
    other = Booking(engine)
    with engine.begin() as conn:
        row = conn.execute(text("select id, source_subject, raw_text, parsed_data from order_intake where id=:i"),
                           {"i": b.intake}).mappings().one()
        evidence = email_customer_evidence(dict(row["parsed_data"]), row["source_subject"], row["raw_text"])
        customer_confirmation_repo.insert_confirmation(
            conn, intake_id=b.intake, actor="acct@example.invalid", role="accounting", customer=DRAFT_CUSTOMER,
            customer_id=conn.execute(text("select id from customers where company_name=:name"),
                                     {"name": DRAFT_CUSTOMER}).scalar_one(),
            normalized_customer=DRAFT_CUSTOMER.upper(), evidence_fingerprint=evidence_fingerprint(row, evidence),
            evidence_status=evidence.status, claims=list(evidence.claims),
        )
    b.rejected("ownership evidence differs")
    other.confirm()  # a valid confirmation for a different intake does not apply here
    b.rejected("ownership evidence differs")


# --- Concurrent confirmations ---

@pytest.mark.parametrize("final, approves", [(DRAFT_CUSTOMER, True), ("Another Shipper LLC", False)])
def test_concurrent_confirmations_resolve_to_the_latest_committed(engine, final, approves):
    b = Booking(engine)
    barrier = threading.Barrier(2)
    first = "Another Shipper LLC" if final == DRAFT_CUSTOMER else DRAFT_CUSTOMER

    def confirm(customer, delay):
        barrier.wait()
        if delay:
            threading.Event().wait(0.4)
        return b.confirm(customer)

    with ThreadPoolExecutor(2) as pool:
        futures = (pool.submit(confirm, first, False), pool.submit(confirm, final, True))
        results = [f.result() for f in futures]
    assert results[1].confirmation_id > results[0].confirmation_id
    if approves:
        assert len(b.approve().created_load_ids) == 4
    else:
        b.rejected("ownership evidence differs")


# --- Other safeguards with a valid confirmation ---

def test_request_type_and_lifecycle_still_apply_with_a_valid_confirmation(engine):
    b = Booking(engine)
    b.confirm()
    with engine.begin() as conn:
        conn.execute(text("update order_intake set request_type='Quote Request' where id=:i"), {"i": b.intake})
    b.rejected("request type 'Quote Request'")
    with engine.begin() as conn:
        conn.execute(text("update order_intake set request_type='New Booking', review_status='Closed' where id=:i"),
                     {"i": b.intake})
    b.rejected("review status 'Closed'")


def test_lookup_outage_still_blocks_with_a_valid_confirmation(engine):
    b = Booking(engine)
    b.confirm()

    def fail(_conn, _cursor, statement, *_args):
        if RESOLVER_SQL in statement:
            raise RuntimeError("synthetic lookup outage")
    event.listen(engine, "before_cursor_execute", fail)
    try:
        b.rejected("lookup_unavailable")
    finally:
        event.remove(engine, "before_cursor_execute", fail)


# --- Confirmation storage: customer validation ---

@pytest.mark.parametrize("value", ["", "   ", "\n\t", "X" * 201])
def test_invalid_confirmed_customer_values_are_rejected_without_writes(engine, value):
    from application.exceptions import ValidationError

    b = Booking(engine)
    # A complete selection for the real record, with only the name invalid.
    kwargs = protected_confirmation_kwargs(b.intake, DRAFT_CUSTOMER)
    before = snapshot(engine)
    with pytest.raises(ValidationError):
        confirm_work_item_customer(b.intake, value, actor=DISPATCHER, **kwargs)
    assert snapshot(engine) == before


def test_a_whitespace_variant_is_refused_and_the_presented_name_binds(engine):
    # EI-1A-WEB-01-FINAL-CLOSURE: the name must be exactly the record's.
    b = Booking(engine)
    variant = f"  {DRAFT_CUSTOMER.replace(' ', '   ')}\n"
    record_id = protected_confirmation_kwargs(b.intake, DRAFT_CUSTOMER)["customer_id"]
    with pytest.raises(ConflictError, match="customer_identity_changed"):
        confirm_work_item_customer(b.intake, variant, actor=DISPATCHER,
                                   **protected_confirmation_kwargs(b.intake, variant, customer_id=record_id))
    confirmation = b.confirm(DRAFT_CUSTOMER)
    assert confirmation.customer == DRAFT_CUSTOMER
    assert len(b.approve().created_load_ids) == 4
