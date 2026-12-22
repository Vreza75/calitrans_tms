"""Test-only seeder for the EI-1A browser-to-FastAPI certification spec
(web/e2e/ei1a-integration-live.spec.ts).

Every command goes through the integration harness, so it only ever runs
against the verified disposable database named by
INBOX_CERTIFICATION_DATABASE_URL / INBOX_CERTIFICATION_DATABASE_IDENTITY.
All rows are synthetic. Prints one JSON object per command.
"""
from __future__ import annotations

import hashlib
import json
import sys
from uuid import uuid4

from sqlalchemy import text

from application.auth.models import ORIGIN_HUMAN_SESSION, AuthenticatedActor, Role
from application.auth.password import hash_password
from application.work_items.movement_commands import approve_container_movements
from db_client import get_engine
from repositories.user_repo import create_user
from tests.integration.operations_inbox.harness import (
    ensure_app_user,
    require_scratch_database_url,
    reset_scratch_schema,
    scratch_database,
)

CUSTOMER = "Synthetic EI Shipper"
OTHER_CUSTOMER = "Synthetic EI Consignee"
ADJACENT_FLOOR = 2 ** 53 + 3  # odd and above 2^53: not an exact JavaScript number
TABLES = ("loads", "status_events", "order_intake", "order_intake_drafts",
          "documents", "load_communications", "domain_events", "dispatcher_actions")


def _intake(conn, *, booking, body, request_type, matched=None, subject="Synthetic EI email", intake_id=None):
    from services.load_matching_service import record_customer_provenance

    parsed = {"Customer": CUSTOMER, "Booking Number": booking, "TYPE": "Export"}
    record_customer_provenance(parsed, subject, body)  # a current-code email record
    return conn.execute(text(f"""
        insert into order_intake ({'id, ' if intake_id else ''}source, source_subject, raw_text, parsed_data,
                                  intake_status, request_type, matched_load_id, conversation_key)
        values ({':id, ' if intake_id else ''}'operations_email', :subject, :body, cast(:parsed as jsonb), 'Synced',
                :type, :matched, :booking)
        returning id
    """), {"id": intake_id, "subject": subject, "body": body, "parsed": json.dumps(parsed), "type": request_type,
           "matched": matched, "booking": booking}).scalar_one()


def _customers(conn, *names):
    conn.execute(text("insert into customers (company_name) values (:name) on conflict do nothing"),
                 [{"name": name} for name in names])


def _next_adjacent_id(conn, table_name):
    """An odd id n >= 2^53 + 3, so n and n + 1 are the same JavaScript number
    (n rounds to its even neighbour n + 1), above every existing id."""
    value = conn.execute(text(f"select greatest(coalesce(max(id), 0) + 1, :floor) from {table_name}"),
                         {"floor": ADJACENT_FLOOR}).scalar_one()
    return value if value % 2 else value + 1


def _load(conn, booking, customer=CUSTOMER, warehouse=None):
    return conn.execute(text("""
        insert into loads (booking_number, customer, warehouse, status) values (:b, :c, :w, 'New') returning id
    """), {"b": booking, "c": customer, "w": warehouse}).scalar_one()


def scenario(engine, name):
    tag = uuid4().hex[:8].upper()
    with engine.begin() as conn:
        if name == "p1_01":
            # The pre-EI-1A matcher persisted this collapsed match (load 1 at 100).
            load = _load(conn, f"EI-5201-{tag}")
            body = (f"Please update the delivery warehouse.\nBooking Number: EI-5201-{tag}\n"
                    f"Booking Number: EI-5202-{tag}\nCustomer: {CUSTOMER}\nWarehouse: Wrong Dock\n")
            intake = _intake(conn, booking=f"EI-5201-{tag}", body=body, request_type="Booking Update",
                             matched=load, subject=f"Warehouse change {tag}")
            return {"intake": intake, "load": load}
        if name == "ambiguous_create":
            booking = f"EI-AMB-{tag}"
            _load(conn, booking)
            _load(conn, booking)
            return {"intake": _intake(conn, booking=booking, body=f"New booking\nBooking Number: {booking}\n",
                                      request_type="New Booking", subject=f"New Booking {booking}")}
        if name == "valid_create":
            booking = f"EI-NEW-{tag}"
            return {"intake": _intake(conn, booking=booking,
                                      body=f"New booking\nBooking Number: {booking}\nCustomer: {CUSTOMER}\n",
                                      request_type="New Booking", subject=f"New Booking {booking}"),
                    "booking": booking}
        if name == "weak_create":
            conn.execute(text("insert into customers (company_name) values (:name) on conflict do nothing"),
                         {"name": CUSTOMER})
            booking = f"EI-WEAK-{tag}"
            return {"intake": _intake(conn, booking=booking, body=f"New booking\nBooking Number: {booking}\n",
                                      request_type="New Booking", subject=f"New Booking {booking}"),
                    "booking": booking}
        # EI-1A-WEB-01: customer confirmation through the Web control.
        if name == "weak_other_customer":
            _customers(conn, CUSTOMER, OTHER_CUSTOMER)
            booking = f"EI-OTHER-{tag}"
            return {"intake": _intake(conn, booking=booking, body=f"New booking\nBooking Number: {booking}\n",
                                      request_type="New Booking", subject=f"New Booking {booking}"),
                    "booking": booking}
        if name == "conflicting_customer":
            _customers(conn, CUSTOMER, OTHER_CUSTOMER)
            booking = f"EI-CONF-{tag}"
            body = f"New booking\nBooking Number: {booking}\nCustomer: {CUSTOMER}\nCustomer: {OTHER_CUSTOMER}\n"
            return {"intake": _intake(conn, booking=booking, body=body, request_type="New Booking",
                                      subject=f"New Booking {booking}")}
        if name == "adjacent_ids":
            # Two customers and two intakes with consecutive ids above 2^53.
            # Returned as strings: JSON numbers this large lose precision in Node.
            first_customer = _next_adjacent_id(conn, "customers")
            names = (f"Adjacent Alpha {tag}", f"Adjacent Beta {tag}")
            for offset, company in enumerate(names):
                conn.execute(text("insert into customers (id, company_name) values (:id, :name)"),
                             {"id": first_customer + offset, "name": company})
            first_intake = _next_adjacent_id(conn, "order_intake")
            intakes = [_intake(conn, booking=f"EI-ADJ{offset}-{tag}", intake_id=first_intake + offset,
                               body=f"New booking\nBooking Number: EI-ADJ{offset}-{tag}\n", request_type="New Booking",
                               subject=f"New Booking EI-ADJ{offset}-{tag}") for offset in (0, 1)]
            return {"intakes": [str(i) for i in intakes],
                    "customers": [{"id": str(first_customer + o), "name": n} for o, n in enumerate(names)]}
        if name == "child_link":
            booking = f"EI-GRP-{tag}"
            source = _intake(conn, booking=booking,
                             body=f"New booking\nBooking Number: {booking}\nCustomer: {CUSTOMER}\n",
                             request_type="New Booking", subject=f"New Booking {booking}")
            conn.execute(text("""
                insert into order_intake_drafts (conversation_key, created_from_intake_id, last_intake_id,
                    container_qty, dispatcher_confirmed_at, customer, booking_number, service_flow,
                    container_size, draft_status, request_stage)
                values (:b, :i, :i, 4, now(), :c, :b, 'Export', '40HC', 'Ready for Order Review',
                        'Dispatcher Confirmed Draft')
            """), {"b": booking, "i": source, "c": CUSTOMER})
    if name == "child_link":
        # LC-01B.1: a human session with a current account in the scratch database.
        ensure_app_user(engine, "ei1a-browser-seed@example.invalid", "dispatcher")
        result = approve_container_movements(
            actor=AuthenticatedActor("ei1a-browser-seed@example.invalid", Role.DISPATCHER, origin=ORIGIN_HUMAN_SESSION),
            intake_id=source, conversation_key=booking, expected_quantity=4,
        )
        with engine.begin() as conn:
            follow = _intake(conn, booking=booking, body=f"Booking Number: {booking}\nPlease link.\n",
                             request_type="Booking Update", subject=f"Re: booking {booking}")
        return {"intake": follow, "child": result.load_ids_by_slot[2]}
    raise SystemExit(f"unknown scenario {name}")


def touch_intake(engine, intake):
    """Change the email evidence after a confirmation (makes it stale)."""
    with engine.begin() as conn:
        conn.execute(text("update order_intake set raw_text = raw_text || :note where id = :i"),
                     {"note": "\nPlease also note the updated cut-off.\n", "i": int(intake)})
    return {"touched": str(intake)}


def rename_customer(engine, customer_id, new_name):
    with engine.begin() as conn:
        conn.execute(text("update customers set company_name = :n where id = :i"), {"n": new_name, "i": int(customer_id)})
    return {"renamed": str(customer_id)}


def add_customer(engine, name):
    with engine.begin() as conn:
        new_id = conn.execute(text("insert into customers (company_name) values (:n) returning id"), {"n": name}).scalar_one()
    return {"customer_id": str(new_id)}


def confirmation_history(engine, intake):
    with engine.connect() as conn:
        rows = conn.execute(text("""
            select id, metadata->>'customer_id' as customer_id from dispatcher_actions
            where intake_id = :i and action_type = 'work_item_customer_confirmed' order by id
        """), {"i": int(intake)}).mappings().all()
    return {"history": [{k: str(v) for k, v in row.items()} for row in rows]}


def confirmation_for(engine, intake):
    with engine.connect() as conn:
        row = conn.execute(text("""
            select id, metadata->>'customer_id' as customer_id, metadata->>'customer' as customer
            from dispatcher_actions where intake_id = :i and action_type = 'work_item_customer_confirmed'
            order by id desc limit 1
        """), {"i": int(intake)}).mappings().first()
    return {"confirmation": None if row is None else {k: str(v) for k, v in row.items()}}


def snapshot(engine):
    with engine.connect() as conn:
        data = {t: conn.execute(text(f"select to_jsonb(r) from {t} r order by r.id")).scalars().all()
                for t in TABLES}
    blob = json.dumps(data, sort_keys=True, default=str)
    return {"sha256": hashlib.sha256(blob.encode()).hexdigest(), **{t: len(v) for t, v in data.items()}}


def loads_for(engine, intake):
    with engine.connect() as conn:
        rows = conn.execute(text("""
            select id, source_movement_slot, warehouse, customer from loads where source_intake_id = :i order by id
        """), {"i": int(intake)}).mappings().all()
    return {"loads": [dict(r) for r in rows]}


def load_row(engine, load_id):
    with engine.connect() as conn:
        return dict(conn.execute(text("select id, warehouse from loads where id=:i"),
                                 {"i": int(load_id)}).mappings().one())


def main(argv):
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
            create_user(email=email, display_name="EI Browser Dispatcher",
                        password_hash=hash_password(password), role="dispatcher")
            out = {"user": email}
        elif command == "scenario":
            out = scenario(engine, args[0])
        elif command == "snapshot":
            out = snapshot(engine)
        elif command == "loads-for":
            out = loads_for(engine, args[0])
        elif command == "load":
            out = load_row(engine, args[0])
        elif command == "touch-intake":
            out = touch_intake(engine, args[0])
        elif command == "confirmation-for":
            out = confirmation_for(engine, args[0])
        elif command == "confirmation-history":
            out = confirmation_history(engine, args[0])
        elif command == "rename-customer":
            out = rename_customer(engine, args[0], args[1])
        elif command == "add-customer":
            out = add_customer(engine, args[0])
        else:
            raise SystemExit(f"unknown command {command}")
    print(json.dumps(out, default=str))


if __name__ == "__main__":
    main(sys.argv[1:])
