"""WEB-INBOX-01: nullable BIGINT identifiers keep their exact values.

Identifiers cross the Web Inbox API as canonical decimal strings (see
api/schemas/identifiers.py); _id() checks that form and compares exactly.

Real FastAPI responses against a disposable PostgreSQL database.
`matched_load_id` and `case_id` are nullable `bigint` columns. On a page
that mixes NULL and populated values, a pandas `read_sql` frame holds them
as float64, which cannot represent every integer above 2**53:
9007199254740993 comes back as 9007199254740992, the ID of a different
record. Identifiers must reach the JSON response exactly as PostgreSQL
stores them.
"""
import json
import os
import re
import secrets
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from tests.version_support import current_load_revision, current_work_item_revision
from api.main import app
from application.auth.password import hash_password
from db_client import get_engine
from repositories.user_repo import create_user
from tests.integration.operations_inbox.harness import (
    require_scratch_database_url,
    reset_scratch_data,
    reset_scratch_schema,
    scratch_database,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires an isolated disposable PostgreSQL target",
)

TWO_53 = 9007199254740992          # 2**53: last integer float64 holds exactly before gaps
TWO_53_PLUS_1 = 9007199254740993   # rounds to 2**53 in float64
BIGINT_MAX = 9223372036854775807
BIGINT_MIN = -9223372036854775808


@pytest.fixture
def api(monkeypatch):
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    reset_scratch_data(url)
    monkeypatch.setenv("SESSION_SECRET_KEY", secrets.token_hex(32))
    monkeypatch.setenv("API_AUTH_DEV_MODE", "false")
    with scratch_database(url):
        engine = get_engine(url)
        email = f"dispatcher-{uuid4().hex[:10]}@example.invalid"
        password = secrets.token_hex(20)
        create_user(email=email, display_name="Inbox BIGINT", password_hash=hash_password(password), role="dispatcher")
        client = TestClient(app)
        login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200
        yield engine, client, {"Authorization": "Bearer " + login.json()["token"]}


def _load(engine, load_id, customer="Synthetic", booking=None):
    with engine.begin() as conn:
        conn.execute(text(
            "insert into loads (id, booking_number, customer, status) values (:i, :b, :c, 'New')"
        ), {"i": load_id, "b": booking or f"BK-{uuid4().hex[:8]}", "c": customer})
    return load_id


# EI-1A (PR #29) authorizes an email load action only with verified customer
# evidence (a customer-master record, the customer labelled in the email, a
# load owned by that customer) and an exact operational identifier naming
# the load. Target and neighbour share the owner; each has its own booking.
SHIPPER = "Synthetic BIGINT Shipper"


def _booking():
    return f"GCR-{uuid4().hex[:5].upper()}{uuid4().int % 10}"


def _authorized_intake(engine, tag, booking, *, load=None, approved=None):
    from services.email_parser import parse_email_text

    body = (f"Customer: {SHIPPER}\nBooking Number: {booking}\n"
            + "".join(f"{k}: {v}\n" for k, v in (approved or {}).items()))
    # Fixed subject: a random hex tag can be extracted as a reference number,
    # an identifier the load lacks (intermittent conflicting_identifiers).
    subject = "Delivery update"
    parsed = parse_email_text(subject, body, "dispatch@shipper.example")
    # A current-code email record: the provenance markers ingestion writes.
    from services.load_matching_service import record_customer_provenance

    record_customer_provenance(parsed, subject, body)
    with engine.begin() as conn:
        conn.execute(text("insert into customers (company_name) select :n where not exists "
                          "(select 1 from customers where company_name = :n)"), {"n": SHIPPER})
        return conn.execute(text("""
            insert into order_intake (source, source_subject, source_sender, raw_text, parsed_data, intake_status,
                                      review_status, request_type, matched_load_id, conversation_key)
            values ('operations_email', :subject, 'dispatch@shipper.example', :body, cast(:parsed as jsonb),
                    'Synced', 'Open', 'Booking Update', :load, :tag)
            returning id
        """), {"subject": subject, "body": body, "parsed": json.dumps(parsed, default=str),
               "load": load, "tag": tag}).scalar_one()


def _case(engine, case_id, tag):
    with engine.begin() as conn:
        conn.execute(text(
            "insert into operations_cases (id, case_number, conversation_key) values (:i, :n, :k)"
        ), {"i": case_id, "n": f"CASE-{uuid4().hex[:8]}", "k": tag})
    return case_id


def _intake(engine, tag, *, load=None, case=None, received=True, intake_id=None, queue=None, parsed=None):
    columns = "source, source_subject, intake_status, review_status, request_type, matched_load_id, " \
              "case_id, confidence_score, source_received_at, conversation_key, work_queue, parsed_data"
    values = "'operations_email', :subject, 'Synced', 'Open', 'Booking Update', :load, :case, 50, " \
             "case when :received then now() else null end, :tag, :queue, cast(:parsed as jsonb)"
    if intake_id is not None:
        columns, values = "id, " + columns, ":id, " + values
    with engine.begin() as conn:
        return conn.execute(text(f"insert into order_intake ({columns}) values ({values}) returning id"), {
            "id": intake_id, "subject": f"{tag} subject", "load": load, "case": case,
            "received": received, "tag": tag, "queue": queue, "parsed": json.dumps(parsed or {}),
        }).scalar_one()


def _list(client, headers, **params):
    response = client.get("/api/v1/work-items", params={"page_size": 25, **params}, headers=headers)
    assert response.status_code == 200, (params, response.text)
    return response


ID_FIELDS = ("id", "matched_load_id", "case_id", "work_item_id", "load_id", "source_work_item_id")


def _id(value):
    """Web Inbox contract: a BIGINT identifier is a canonical decimal string
    (or null). Returns the exact int for comparison."""
    if value is None:
        return None
    assert isinstance(value, str) and re.fullmatch(r"-?(0|[1-9][0-9]*)", value), repr(value)
    return int(value)


def _exact(item):
    return {key: (_id(value) if key in ID_FIELDS else value) for key, value in item.items()}


def _items(response):
    return {_id(item["id"]): _exact(item) for item in json.loads(response.text)["items"]}


def _json_has(response, field, value):
    """The literal decimal string in the response body (or a bare null)."""
    literal = "null" if value == "null" else f'"{value}"'
    return re.search(rf'"{field}":\s*{literal}(?=[,}}])', response.text) is not None


def test_mixed_matched_load_ids_keep_exact_bigint_values(api):
    engine, client, headers = api
    tag = f"BI-M-{uuid4().hex[:6]}"
    lower, upper = _load(engine, TWO_53), _load(engine, TWO_53_PLUS_1)
    a, b = _intake(engine, tag, load=lower), _intake(engine, tag, load=upper)
    null = _intake(engine, tag)
    response = _list(client, headers, search=tag)
    items = _items(response)
    assert items[a]["matched_load_id"] == TWO_53
    assert items[b]["matched_load_id"] == TWO_53_PLUS_1
    assert items[null]["matched_load_id"] is None
    assert items[a]["matched_load_id"] != items[b]["matched_load_id"]
    assert _json_has(response, "matched_load_id", TWO_53_PLUS_1)
    assert _json_has(response, "matched_load_id", TWO_53)
    assert _json_has(response, "matched_load_id", "null")


def test_mixed_case_ids_keep_exact_bigint_values(api):
    engine, client, headers = api
    tag = f"BI-C-{uuid4().hex[:6]}"
    lower, upper = _case(engine, TWO_53, tag), _case(engine, TWO_53_PLUS_1, tag)
    a, b = _intake(engine, tag, case=lower), _intake(engine, tag, case=upper)
    null = _intake(engine, tag)
    response = _list(client, headers, search=tag)
    items = _items(response)
    assert (items[a]["case_id"], items[b]["case_id"], items[null]["case_id"]) == (TWO_53, TWO_53_PLUS_1, None)
    assert _json_has(response, "case_id", TWO_53_PLUS_1)
    assert all(item["matched_load_id"] is None for item in items.values())


def test_signed_bigint_limits_round_trip(api):
    engine, client, headers = api
    tag = f"BI-L-{uuid4().hex[:6]}"
    top = _intake(engine, tag, load=_load(engine, BIGINT_MAX), case=_case(engine, BIGINT_MAX, tag),
                  intake_id=BIGINT_MAX)
    bottom = _intake(engine, tag, load=_load(engine, BIGINT_MIN), case=_case(engine, BIGINT_MIN, tag),
                     intake_id=BIGINT_MIN)
    null = _intake(engine, tag)
    response = _list(client, headers, search=tag)
    items = _items(response)
    assert (items[top]["matched_load_id"], items[top]["case_id"]) == (BIGINT_MAX, BIGINT_MAX)
    assert (items[bottom]["matched_load_id"], items[bottom]["case_id"]) == (BIGINT_MIN, BIGINT_MIN)
    assert items[null]["matched_load_id"] is None and items[null]["case_id"] is None
    for value in (BIGINT_MAX, BIGINT_MIN):
        assert _json_has(response, "id", value)
        assert _json_has(response, "matched_load_id", value)
        assert _json_has(response, "case_id", value)
    for intake, value in ((top, BIGINT_MAX), (bottom, BIGINT_MIN)):
        detail = client.get(f"/api/v1/work-items/{intake}", headers=headers)
        assert detail.status_code == 200, detail.text
        assert _exact(json.loads(detail.text))["id"] == value
        assert _exact(json.loads(detail.text))["matched_load_id"] == value


def test_pagination_filters_and_sort_keep_exact_values(api):
    """Allowed page sizes are 10/25/50 (work_item_repo.ALLOWED_PAGE_SIZES)."""
    engine, client, headers = api
    tag = f"BI-P-{uuid4().hex[:6]}"
    expected, queues = {}, {}
    for i in range(12):
        load = _load(engine, TWO_53 + i) if i % 2 else None
        case = _case(engine, TWO_53 + 100 + i, tag) if i % 3 == 0 else None
        queue = "Existing Load Updates" if i % 2 else "New Orders"
        intake = _intake(engine, tag, load=load, case=case, received=bool(i % 4), queue=queue,
                         intake_id=TWO_53 + 1000 + i)  # BIGINT intake IDs across the 2**53 gap
        expected[intake], queues[intake] = (load, case), queue

    seen = {}
    for page in (1, 2):
        response = _list(client, headers, search=tag, page=page, page_size=10)
        body = json.loads(response.text)
        assert (body["total_items"], body["total_pages"], body["page"]) == (12, 2, page)
        assert len(body["items"]) == (10 if page == 1 else 2)
        assert not set(seen) & set(_items(response))  # no row on two pages
        seen.update(_items(response))
    assert {i: (seen[i]["matched_load_id"], seen[i]["case_id"]) for i in seen} == expected

    for params, wanted in (({"status": "Open"}, set(expected)), ({"subject": tag}, set(expected)),
                           ({"queue": "Existing Load Updates"},
                            {i for i in expected if queues[i] == "Existing Load Updates"}),
                           ({"queue": "New Orders"}, {i for i in expected if queues[i] == "New Orders"})):
        items = _items(_list(client, headers, search=tag, **params))
        assert set(items) == wanted, params
        assert all((items[i]["matched_load_id"], items[i]["case_id"]) == expected[i] for i in items), params

    # PostgreSQL decides the order (work_item_repo.SORTABLE_COLUMNS); the
    # response keeps exactly the IDs it sorted, across both pages.
    for direction in ("asc", "desc"):
        ordered = []
        for page in (1, 2):
            body = json.loads(_list(client, headers, search=tag, sort_by="id", sort_direction=direction,
                                    page=page, page_size=10).text)
            ordered += [_id(item["id"]) for item in body["items"]]
        assert ordered == sorted(expected, reverse=direction == "desc")


def test_detail_and_list_agree_on_bigint_load_ids(api):
    engine, client, headers = api
    tag = f"BI-D-{uuid4().hex[:6]}"
    a = _intake(engine, tag, load=_load(engine, TWO_53))
    b = _intake(engine, tag, load=_load(engine, TWO_53_PLUS_1))
    null = _intake(engine, tag, received=False)
    listed = _items(_list(client, headers, search=tag))
    for intake in (a, b, null):
        detail = client.get(f"/api/v1/work-items/{intake}", headers=headers)
        assert detail.status_code == 200, detail.text
        body = _exact(json.loads(detail.text))
        assert body["id"] == intake
        assert body["matched_load_id"] == listed[intake]["matched_load_id"]
    raw = json.loads(client.get(f"/api/v1/work-items/{b}", headers=headers).text)
    assert raw["matched_load_id"] == str(TWO_53_PLUS_1)


def test_nullable_timestamps_beside_bigint_ids(api):
    engine, client, headers = api
    tag = f"BI-T-{uuid4().hex[:6]}"
    stamped = _intake(engine, tag, load=_load(engine, TWO_53_PLUS_1), case=_case(engine, TWO_53_PLUS_1, tag))
    missing = _intake(engine, tag, received=False)
    items = _items(_list(client, headers, search=tag))
    assert items[stamped]["source_received_at"] is not None
    assert items[missing]["source_received_at"] is None
    assert items[stamped]["matched_load_id"] == TWO_53_PLUS_1 and items[stamped]["case_id"] == TWO_53_PLUS_1
    conversation = client.get(f"/api/v1/work-items/{stamped}/conversation", headers=headers)
    assert conversation.status_code == 200, conversation.text
    stamps = {_id(m["id"]): m["source_received_at"] for m in json.loads(conversation.text)["messages"]}
    assert stamps[missing] is None and stamps[stamped] is not None


def test_ordinary_ids_are_unchanged(api):
    engine, client, headers = api
    tag = f"BI-O-{uuid4().hex[:6]}"
    with engine.begin() as conn:
        load = conn.execute(text(
            "insert into loads (booking_number, customer, status) values ('BK-ORD', 'Synthetic', 'New') returning id"
        )).scalar_one()
    matched, null = _intake(engine, tag, load=load), _intake(engine, tag)
    response = _list(client, headers, search=tag)
    items = _items(response)
    assert items[matched]["matched_load_id"] == load and isinstance(items[matched]["matched_load_id"], int)
    assert items[null]["matched_load_id"] is None
    assert _json_has(response, "matched_load_id", load)
    # Never a JSON number (integer or float) for an identifier.
    assert not re.search(r'"(id|matched_load_id|case_id)":\s*-?\d', response.text)


# --- Mutations: the exact identifier, and only that record -------------

TARGET = TWO_53 + 3      # Number("9007199254740995") === 9007199254740996 in JavaScript
NEIGHBOUR = TWO_53 + 4


def _load_state(engine, *loads):
    with engine.connect() as conn:
        return {load: conn.execute(text(
            "select warehouse, (select count(*) from load_communications c where c.load_id = l.id) "
            "from loads l where l.id = :i"), {"i": load}).one()._tuple() for load in loads}


def _snapshot(engine):
    """Complete rows of every table an email load action can write."""
    with engine.connect() as conn:
        return tuple(conn.execute(text(f"select * from {table} order by id")).all() for table in (
            "loads", "load_communications", "order_intake", "operations_cases", "dispatcher_actions",
        ))


def test_update_load_changes_only_the_exact_large_target(api):
    engine, client, headers = api
    tag = f"BI-U-{uuid4().hex[:6]}"
    target_booking = _booking()
    _load(engine, TARGET, SHIPPER, target_booking), _load(engine, NEIGHBOUR, SHIPPER, _booking())
    intake = _authorized_intake(engine, tag, target_booking, load=TARGET, approved={"Warehouse": f"{tag}-WH"})

    response = client.post(f"/api/v1/work-items/{intake}/update-load", headers=headers,
                           json={"load_id": str(TARGET), "approved_fields": {"Warehouse": f"{tag}-WH"},
                                 "expected_row_revision": current_work_item_revision(engine, intake),
                                 "expected_load_row_revision": current_load_revision(engine, TARGET)})
    assert response.status_code == 200, response.text
    assert _id(json.loads(response.text)["load_id"]) == TARGET
    assert _load_state(engine, TARGET, NEIGHBOUR) == {TARGET: (f"{tag}-WH", 1), NEIGHBOUR: (None, 0)}
    detail = _exact(json.loads(client.get(f"/api/v1/work-items/{intake}", headers=headers).text))
    assert detail["matched_load_id"] == TARGET


@pytest.mark.parametrize("load_id", [NEIGHBOUR, float(TARGET), "9.007199254740995e15", str(2**63)])
def test_rounded_or_invalid_load_id_is_refused_with_zero_writes(api, load_id):
    """A JSON number this large may already be rounded (the browser sent
    9007199254740996 for 9007199254740995): refuse it rather than write."""
    engine, client, headers = api
    tag = f"BI-R-{uuid4().hex[:6]}"
    _load(engine, TARGET), _load(engine, NEIGHBOUR)
    intake = _intake(engine, tag, load=TARGET, parsed={"Warehouse": f"{tag}-WH"})
    before = _snapshot(engine)
    v = {"expected_row_revision": current_work_item_revision(engine, intake), "expected_load_row_revision": current_load_revision(engine, TARGET)}
    for path, body in (("update-load", {"load_id": load_id, "approved_fields": {"Warehouse": "X"}, **v}),
                       ("link-load", {"load_id": load_id, **v})):
        response = client.post(f"/api/v1/work-items/{intake}/{path}", headers=headers, json=body)
        assert response.status_code == 422, (path, response.text)
        assert json.loads(response.text)["error"]["code"] == "VALIDATION_ERROR"
    assert _snapshot(engine) == before


def test_link_load_binds_the_exact_large_id(api):
    engine, client, headers = api
    tag = f"BI-K-{uuid4().hex[:6]}"
    target_booking = _booking()
    _load(engine, TARGET, SHIPPER, target_booking), _load(engine, NEIGHBOUR, SHIPPER, _booking())
    intake = _authorized_intake(engine, tag, target_booking)
    response = client.post(f"/api/v1/work-items/{intake}/link-load", headers=headers, json={"load_id": str(TARGET), "expected_row_revision": current_work_item_revision(engine, intake), "expected_load_row_revision": current_load_revision(engine, TARGET)})
    assert response.status_code == 200, response.text
    assert _id(json.loads(response.text)["work_item_id"]) == intake
    with engine.connect() as conn:
        assert conn.execute(text("select matched_load_id from order_intake where id = :i"),
                            {"i": intake}).scalar_one() == TARGET


@pytest.mark.parametrize("raw", [str(2**63), "-9223372036854775809", "abc", "1.5"])
def test_out_of_range_path_ids_are_refused_before_postgresql(api, raw):
    engine, client, headers = api
    for path in (f"/api/v1/work-items/{raw}", f"/api/v1/work-items/{raw}/conversation"):
        response = client.get(path, headers=headers)
        assert response.status_code == 422, (path, response.text)


def test_exact_but_wrong_target_is_refused_by_the_email_load_guard(api):
    """PR #30 delivers the exact id; PR #29 then requires it to be the load
    the email names. The neighbour (same owner, different booking) is
    refused with zero writes for update and link alike."""
    engine, client, headers = api
    tag = f"BI-W-{uuid4().hex[:6]}"
    target_booking = _booking()
    _load(engine, TARGET, SHIPPER, target_booking), _load(engine, NEIGHBOUR, SHIPPER, _booking())
    intake = _authorized_intake(engine, tag, target_booking, load=TARGET, approved={"Warehouse": f"{tag}-WH"})
    before = _snapshot(engine)
    v = {"expected_row_revision": current_work_item_revision(engine, intake), "expected_load_row_revision": current_load_revision(engine, NEIGHBOUR)}
    for path, body in (("update-load", {"load_id": str(NEIGHBOUR), "approved_fields": {"Warehouse": f"{tag}-WH"}, **v}),
                       ("link-load", {"load_id": str(NEIGHBOUR), **v})):
        response = client.post(f"/api/v1/work-items/{intake}/{path}", headers=headers, json=body)
        assert response.status_code == 409, (path, response.text)
    assert _snapshot(engine) == before
