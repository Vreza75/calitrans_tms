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
        else:
            raise SystemExit(f"unknown command {command}")
    print(json.dumps(out))


if __name__ == "__main__":
    main(sys.argv[1:])
