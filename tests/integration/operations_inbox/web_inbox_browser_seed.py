"""Test-only seeder for web/e2e/web-inbox-nullable-live.spec.ts (WEB-INBOX-01).

Runs only through the integration harness against the verified disposable
database named by INBOX_CERTIFICATION_DATABASE_URL /
INBOX_CERTIFICATION_DATABASE_IDENTITY. All rows are synthetic. Prints one
JSON object per command.
"""
from __future__ import annotations

import json
import sys
from uuid import uuid4

from sqlalchemy import text

from application.auth.password import hash_password
from db_client import get_engine
from repositories.user_repo import create_user
from tests.integration.operations_inbox.harness import (
    require_scratch_database_url,
    reset_scratch_schema,
    scratch_database,
)


def mixed(engine, count: int) -> dict:
    """`count` open rows under one unique tag; every odd row is matched to a
    load, every third row has a case, every fourth has no received time."""
    tag = f"WEBINBOX-{uuid4().hex[:8].upper()}"
    matched, unmatched = [], []
    with engine.begin() as conn:
        for i in range(count):
            load = case = None
            if i % 2:
                load = conn.execute(text(
                    "insert into loads (booking_number, customer, status) values (:b, 'Synthetic', 'New') returning id"
                ), {"b": f"{tag}-{i}"}).scalar_one()
            if i % 3 == 0:
                case = conn.execute(text(
                    "insert into operations_cases (case_number, conversation_key) values (:n, :k) returning id"
                ), {"n": f"{tag}-CASE-{i}", "k": tag}).scalar_one()
            intake = conn.execute(text("""
                insert into order_intake (source, source_subject, intake_status, review_status, request_type,
                                          work_queue, matched_load_id, case_id, source_received_at, conversation_key)
                values ('operations_email', :subject, 'Synced', 'Open', :type, :queue, :load, :case,
                        case when :received then now() - make_interval(mins => :i) else null end, :tag)
                returning id
            """), {"subject": f"{tag} item {i:02d}", "type": "Booking Update" if load else "New Booking",
                   "queue": "Existing Load Updates" if load else "New Orders", "load": load, "case": case,
                   "received": bool(i % 4), "i": i, "tag": tag}).scalar_one()
            (matched if load else unmatched).append({"intake": intake, "load": load, "case": case})
    return {"tag": tag, "matched": matched, "unmatched": unmatched}


def bigint(engine) -> dict:
    """Open rows whose nullable BIGINT matched_load_id / case_id straddle
    2**53, beside a null row. Intake IDs stay ordinary (they are the URL
    navigation key). IDs are printed as strings: a JSON number would be
    rounded by the Node test runner's own JSON.parse."""
    tag = f"WEBBIG-{uuid4().hex[:8].upper()}"
    rows = []
    with engine.begin() as conn:
        for i, (load, case) in enumerate(((2**53, None), (2**53 + 1, 2**53 + 1), (None, 2**53))):
            if load is not None:
                conn.execute(text("insert into loads (id, booking_number, customer, status) "
                                  "values (:i, :b, 'Synthetic', 'New')"), {"i": load, "b": f"{tag}-{i}"})
            if case is not None:
                conn.execute(text("insert into operations_cases (id, case_number, conversation_key) "
                                  "values (:i, :n, :k)"), {"i": case, "n": f"{tag}-CASE-{i}", "k": tag})
            intake = conn.execute(text("""
                insert into order_intake (source, source_subject, intake_status, review_status, request_type,
                                          work_queue, matched_load_id, case_id, source_received_at, conversation_key)
                values ('operations_email', :subject, 'Synced', 'Open', 'Booking Update', 'Existing Load Updates',
                        :load, :case, now() - make_interval(mins => :i), :tag)
                returning id
            """), {"subject": f"{tag} item {i:02d}", "load": load, "case": case, "i": i, "tag": tag}).scalar_one()
            rows.append({"intake": str(intake), "load": None if load is None else str(load),
                         "case": None if case is None else str(case)})
    return {"tag": tag, "rows": rows}


# EI-1A (PR #29): an email load action needs verified customer evidence and an
# exact operational identifier naming the load. The mutation rows carry
# both: a customer-master record, loads owned by it with their own bookings,
# and an email that labels the customer and names the target's booking.
# Subjects are fixed: a hex tag in a subject can be read as a reference.
SHIPPER = "Synthetic Web Shipper"
SENDER = "dispatch@shipper.example"


def _authorized_email(conn, subject: str, booking: str, extra: dict | None = None) -> tuple[str, str]:
    from services.email_parser import parse_email_text

    conn.execute(text("insert into customers (company_name) select :n where not exists "
                      "(select 1 from customers where company_name = :n)"), {"n": SHIPPER})
    body = f"Customer: {SHIPPER}\nBooking Number: {booking}\n" + "".join(
        f"{key}: {value}\n" for key, value in (extra or {}).items())
    from services.load_matching_service import record_customer_provenance

    parsed = parse_email_text(subject, body, SENDER)
    record_customer_provenance(parsed, subject, body)  # a current-code email record
    return body, json.dumps(parsed, default=str)


def _loads(conn, *ids: int) -> list[str]:
    bookings = []
    for load_id in ids:
        booking = f"GCR-{uuid4().hex[:5].upper()}{uuid4().int % 10}"
        conn.execute(text("insert into loads (id, booking_number, customer, status) values (:i, :b, :c, 'New')"),
                     {"i": load_id, "b": booking, "c": SHIPPER})
        bookings.append(booking)
    return bookings


def bigint_update(engine) -> dict:
    """A work item matched to load 2**53 + 3 beside load 2**53 + 4, the value
    a JavaScript number rounds 2**53 + 3 to. (2**53 and 2**53 + 1 are taken
    by the bigint() rows.) Both loads start with no warehouse; the email
    proposes one for the target. IDs are printed as strings."""
    tag = f"WEBMUT-{uuid4().hex[:8].upper()}"
    target, neighbour = 2**53 + 3, 2**53 + 4
    warehouse = f"{tag}-WH"
    with engine.begin() as conn:
        target_booking, _ = _loads(conn, target, neighbour)
        body, parsed = _authorized_email(conn, "Delivery update", target_booking, {"Warehouse": warehouse})
        intake = conn.execute(text("""
            insert into order_intake (source, source_subject, source_sender, raw_text, parsed_data, intake_status,
                                      review_status, request_type, work_queue, matched_load_id,
                                      source_received_at, conversation_key)
            values ('operations_email', 'Delivery update', :sender, :body, cast(:parsed as jsonb), 'Synced',
                    'Open', 'Booking Update', 'Existing Load Updates', :load, now(), :tag)
            returning id
        """), {"sender": SENDER, "body": body, "parsed": parsed, "load": target, "tag": tag}).scalar_one()
    return {"tag": tag, "intake": str(intake), "target": str(target), "neighbour": str(neighbour),
            "warehouse": warehouse}


def bigint_link(engine) -> dict:
    """An unmatched work item plus load 2**53 + 7 and the load a JavaScript
    number rounds it to (float64 rounding, same as Python's float()). The
    email names the target's booking. IDs are printed as strings."""
    tag = f"WEBLINK-{uuid4().hex[:8].upper()}"
    target = 2**53 + 7
    neighbour = int(float(target))
    assert neighbour != target
    with engine.begin() as conn:
        target_booking, _ = _loads(conn, target, neighbour)
        body, parsed = _authorized_email(conn, "Booking follow-up", target_booking)
        intake = conn.execute(text("""
            insert into order_intake (source, source_subject, source_sender, raw_text, parsed_data, intake_status,
                                      review_status, request_type, work_queue, source_received_at, conversation_key)
            values ('operations_email', 'Booking follow-up', :sender, :body, cast(:parsed as jsonb), 'Synced',
                    'Open', 'New Booking', 'New Orders', now(), :tag)
            returning id
        """), {"sender": SENDER, "body": body, "parsed": parsed, "tag": tag}).scalar_one()
    return {"tag": tag, "intake": str(intake), "target": str(target), "neighbour": str(neighbour)}


def zero(engine) -> dict:
    """A work item whose id is 0, for "-0" navigation canonicalization."""
    tag = f"WEBZERO-{uuid4().hex[:8].upper()}"
    with engine.begin() as conn:
        conn.execute(text("""
            insert into order_intake (id, source, source_subject, intake_status, review_status, request_type,
                                      work_queue, source_received_at, conversation_key)
            values (0, 'operations_email', :subject, 'Synced', 'Open', 'New Booking', 'New Orders', now(), :tag)
        """), {"subject": f"{tag} zero", "tag": tag})
    return {"tag": tag, "intake": "0"}


def state(engine, intake: str, *loads: str) -> dict:
    """What each load received, read straight from PostgreSQL."""
    with engine.connect() as conn:
        matched = conn.execute(text("select matched_load_id from order_intake where id = :i"),
                               {"i": int(intake)}).scalar_one()
        out = {}
        for load in loads:
            warehouse = conn.execute(text("select warehouse from loads where id = :i"),
                                     {"i": int(load)}).scalar_one()
            communications = conn.execute(text("select count(*) from load_communications where load_id = :i"),
                                          {"i": int(load)}).scalar_one()
            out[load] = {"warehouse": warehouse, "communications": int(communications)}
    return {"intake_matched_load_id": None if matched is None else str(matched), "loads": out}


def main(argv: list[str]) -> None:
    url = require_scratch_database_url()
    command, *args = argv
    if command == "reset":
        reset_scratch_schema(url)
        print(json.dumps({"reset": True}))
        return
    with scratch_database(url):
        engine = get_engine(url)
        if command == "user":
            email, password = args
            create_user(email=email, display_name="Inbox Browser Dispatcher",
                        password_hash=hash_password(password), role="dispatcher")
            out: dict = {"user": email}
        elif command == "mixed":
            out = mixed(engine, int(args[0]))
        elif command == "bigint":
            out = bigint(engine)
        elif command == "bigint_update":
            out = bigint_update(engine)
        elif command == "bigint_link":
            out = bigint_link(engine)
        elif command == "zero":
            out = zero(engine)
        elif command == "state":
            out = state(engine, *args)
        else:
            raise SystemExit(f"unknown command {command}")
    print(json.dumps(out))


if __name__ == "__main__":
    main(sys.argv[1:])
