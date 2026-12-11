"""WEB-INBOX-01: GET /api/v1/work-items with nullable identifiers.

Real FastAPI responses against a disposable PostgreSQL database. A page
that mixes null and populated nullable integer columns makes pandas promote
them to float NaN; NaN is truthy, so the old `int(x) if x else None`
conversion raised `ValueError: cannot convert float NaN to integer` (HTTP
500).
"""
import os
import secrets
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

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
        create_user(email=email, display_name="Inbox List", password_hash=hash_password(password), role="dispatcher")
        client = TestClient(app)
        login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200
        yield engine, client, {"Authorization": "Bearer " + login.json()["token"]}


def _seed(engine, tag, *, matched=False, case=False, confidence=50, received=True):
    with engine.begin() as conn:
        load_id = conn.execute(text(
            "insert into loads (booking_number, customer, status) values (:b, 'Synthetic', 'New') returning id"
        ), {"b": f"{tag}-LOAD"}).scalar_one() if matched else None
        case_id = conn.execute(text(
            "insert into operations_cases (case_number, conversation_key) values (:n, :k) returning id"
        ), {"n": f"{tag}-CASE-{uuid4().hex[:6]}", "k": tag}).scalar_one() if case else None
        return conn.execute(text("""
            insert into order_intake (source, source_subject, intake_status, review_status, request_type,
                                      matched_load_id, case_id, confidence_score, source_received_at, conversation_key)
            values ('operations_email', :subject, 'Synced', 'Open', 'Booking Update',
                    :load, :case, :conf, case when :received then now() else null end, :tag)
            returning id
        """), {"subject": f"{tag} subject", "load": load_id, "case": case_id, "conf": confidence,
               "received": received, "tag": tag}).scalar_one(), load_id, case_id


def _list(client, headers, **params):
    return client.get("/api/v1/work-items", params={"page_size": 25, **params}, headers=headers)


def _id(value):
    """Web Inbox contract: BIGINT ids are canonical decimal strings (or null)."""
    if value is None:
        return None
    assert isinstance(value, str) and value.lstrip("-").isdigit(), repr(value)
    return int(value)


def _exact(item):
    return {k: (_id(v) if k in ("id", "matched_load_id", "case_id") else v) for k, v in item.items()}


def _by_id(body):
    return {_id(item["id"]): _exact(item) for item in body["items"]}


def test_matched_only_page(api):
    engine, client, headers = api
    tag = f"WI-M-{uuid4().hex[:6]}"
    seeded = [_seed(engine, tag, matched=True) for _ in range(2)]
    response = _list(client, headers, search=tag)
    assert response.status_code == 200, response.text
    items = _by_id(response.json())
    assert {i: items[i]["matched_load_id"] for i, _, _ in seeded} == {i: load for i, load, _ in seeded}


def test_unmatched_only_page(api):
    engine, client, headers = api
    tag = f"WI-U-{uuid4().hex[:6]}"
    seeded = [_seed(engine, tag) for _ in range(2)]
    response = _list(client, headers, search=tag)
    assert response.status_code == 200, response.text
    assert all(item["matched_load_id"] is None for item in response.json()["items"])
    assert len(response.json()["items"]) == len(seeded)


def test_mixed_matched_and_unmatched_page(api):
    engine, client, headers = api
    tag = f"WI-X-{uuid4().hex[:6]}"
    matched = _seed(engine, tag, matched=True)
    unmatched = _seed(engine, tag)
    response = _list(client, headers, search=tag)
    assert response.status_code == 200, response.text
    items = _by_id(response.json())
    assert items[matched[0]]["matched_load_id"] == matched[1]
    assert items[unmatched[0]]["matched_load_id"] is None
    assert isinstance(items[matched[0]]["matched_load_id"], int)


def test_mixed_nullable_case_ids_and_received_at(api):
    """confidence_score is NOT NULL in the schema, so it cannot mix nulls."""
    engine, client, headers = api
    tag = f"WI-C-{uuid4().hex[:6]}"
    with_case = _seed(engine, tag, matched=True, case=True, confidence=80)
    without_case = _seed(engine, tag, confidence=0, received=False)
    response = _list(client, headers, search=tag)
    assert response.status_code == 200, response.text
    items = _by_id(response.json())
    assert items[with_case[0]]["case_id"] == with_case[2]
    assert items[without_case[0]]["case_id"] is None
    assert items[with_case[0]]["confidence_score"] == 80
    assert items[without_case[0]]["confidence_score"] == 0
    assert items[without_case[0]]["source_received_at"] is None
    assert items[with_case[0]]["source_received_at"] is not None


def test_pagination_and_filters_over_mixed_rows(api):
    """Allowed page sizes are 10/25/50 (work_item_repo.ALLOWED_PAGE_SIZES)."""
    engine, client, headers = api
    tag = f"WI-P-{uuid4().hex[:6]}"
    seeded = [_seed(engine, tag, matched=bool(i % 2), case=bool(i % 3 == 0), received=bool(i % 4))
              for i in range(12)]
    seen = {}
    for page in (1, 2):
        response = _list(client, headers, search=tag, page=page, page_size=10)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total_items"] == 12 and body["total_pages"] == 2 and body["page"] == page
        assert len(body["items"]) == (10 if page == 1 else 2)
        seen.update(_by_id(body))
    assert set(seen) == {i for i, _, _ in seeded}
    for intake, load, case in seeded:
        assert seen[intake]["matched_load_id"] == load and seen[intake]["case_id"] == case

    for params in ({"status": "Open"}, {"subject": tag}, {"queue": "Existing Loads"},
                   {"sort_by": "matched_load_id", "sort_direction": "asc"},
                   {"sort_by": "received_at", "sort_direction": "asc"}):
        response = _list(client, headers, search=tag, **params)
        assert response.status_code == 200, (params, response.text)


def test_detail_and_conversation_with_null_received_at(api):
    engine, client, headers = api
    tag = f"WI-D-{uuid4().hex[:6]}"
    received = _seed(engine, tag, matched=True)
    missing = _seed(engine, tag, received=False)
    detail = client.get(f"/api/v1/work-items/{missing[0]}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["source_received_at"] is None and detail.json()["matched_load_id"] is None
    conversation = client.get(f"/api/v1/work-items/{received[0]}/conversation", headers=headers)
    assert conversation.status_code == 200, conversation.text
    stamps = {_id(m["id"]): m["source_received_at"] for m in conversation.json()["messages"]}
    assert stamps[missing[0]] is None and stamps[received[0]] is not None


def test_mixed_case_ids_on_an_all_unmatched_page(api):
    """case_id fails the same way on its own: every row unmatched, cases mixed."""
    engine, client, headers = api
    tag = f"WI-K-{uuid4().hex[:6]}"
    with_case = _seed(engine, tag, case=True)
    without_case = _seed(engine, tag)
    response = _list(client, headers, search=tag)
    assert response.status_code == 200, response.text
    items = _by_id(response.json())
    assert items[with_case[0]]["case_id"] == with_case[2]
    assert items[without_case[0]]["case_id"] is None
    assert all(item["matched_load_id"] is None for item in items.values())
