"""Web Inbox identifier contract (api/schemas/identifiers.py).

BIGINT identifiers cross the Web Inbox API as canonical decimal strings and
are exact Python ints inside the server. Invalid or out-of-range values are
rejected at request validation (422) - the command is never called.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from api.schemas.identifiers import BIGINT_MAX, BIGINT_MIN, parse_identifier
from api.schemas.work_items import WorkItemSummaryOut
from application.loads.models import UpdateLoadResult
from tests.auth_support import session_client
from tests.version_support import REVISION_TEXT

TARGET = 9007199254740995      # Number("9007199254740995") === 9007199254740996 in JavaScript
NEIGHBOUR = 9007199254740996


@pytest.fixture
def client(accounts) -> TestClient:
    # LC-01B.1: a signed session for a synthetic admin account (no dev bypass).
    return session_client(accounts)


@pytest.mark.parametrize("value, expected", [
    ("0", 0), ("42", 42), (str(TARGET), TARGET), (str(BIGINT_MAX), BIGINT_MAX), (str(BIGINT_MIN), BIGINT_MIN),
    (7, 7), (2**53 - 1, 2**53 - 1), (-(2**53 - 1), -(2**53 - 1)),  # ordinary JSON integers stay accepted
])
def test_valid_identifiers_parse_exactly(value, expected):
    assert parse_identifier(value) == expected
    assert type(parse_identifier(value)) is int


@pytest.mark.parametrize("value", [
    True, False, 1.0, float(TARGET), None, [], "", " 7", "7 ", "+7", "007", "-0x1", "1e3", "1.0", "abc",
    str(BIGINT_MAX + 1), str(BIGINT_MIN - 1), "99999999999999999999",
    2**53, NEIGHBOUR,  # a JSON number this large may already have been rounded by its sender
])
def test_invalid_identifiers_are_rejected(value):
    with pytest.raises(ValueError):
        parse_identifier(value)


def test_update_load_passes_the_exact_string_id_to_the_command(client, monkeypatch):
    from api.routers import work_items as router_module

    calls = []

    def command(work_item_id, load_id, approved_fields, *, actor, expected_row_revision, expected_load_row_revision, fill_blank_only):
        calls.append((work_item_id, load_id))
        return UpdateLoadResult(ok=True, load_id=load_id, updated_fields=["warehouse"], skipped_fields=[], work_item_row_revision=8, load_row_revision=5)

    monkeypatch.setattr(router_module, "update_load_from_work_item", command)
    r = client.post(f"/api/v1/work-items/{TARGET + 2}/update-load",
                    json={"load_id": str(TARGET), "approved_fields": {"Warehouse": "W"}, "expected_row_revision": REVISION_TEXT,
                          "expected_load_row_revision": REVISION_TEXT})
    assert r.status_code == 200, r.text
    assert calls == [(TARGET + 2, TARGET)]
    assert type(calls[0][1]) is int
    assert r.json()["load_id"] == str(TARGET)
    assert f'"load_id":"{TARGET}"' in r.text


@pytest.mark.parametrize("load_id", [NEIGHBOUR, "1e3", "1.5", True, "", "abc", str(BIGINT_MAX + 1), None])
def test_update_and_link_reject_invalid_load_ids_before_any_command(client, monkeypatch, load_id):
    from api.routers import work_items as router_module

    def never(*args, **kwargs):
        raise AssertionError("command must not run for an invalid identifier")

    monkeypatch.setattr(router_module, "update_load_from_work_item", never)
    monkeypatch.setattr(router_module.work_item_commands, "link_work_item_to_load", never)
    for path, body in (("update-load", {"load_id": load_id, "approved_fields": {}}), ("link-load", {"load_id": load_id})):
        r = client.post(f"/api/v1/work-items/1/{path}", json=body)
        assert r.status_code == 422, (path, load_id, r.text)
        assert r.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("raw", ["abc", "1.5", "007", "%2B7", str(BIGINT_MAX + 1), "-9223372036854775809"])
def test_work_item_path_ids_are_validated(client, monkeypatch, raw):
    from api.routers import work_items as router_module

    def never(*args, **kwargs):
        raise AssertionError("query must not run for an invalid identifier")

    monkeypatch.setattr(router_module, "get_work_item_detail", never)
    r = client.get(f"/api/v1/work-items/{raw}")
    assert r.status_code == 422, (raw, r.text)


@pytest.mark.parametrize("raw", ["abc", "1.5", str(BIGINT_MAX + 1)])
def test_attachment_work_item_id_is_validated(client, monkeypatch, raw):
    from api.routers import attachments as router_module

    def never(*args, **kwargs):
        raise AssertionError("attachment read must not run for an invalid identifier")

    monkeypatch.setattr(router_module, "get_attachment_bytes", never)
    r = client.get(f"/api/v1/attachments/ref/content?work_item_id={raw}")
    assert r.status_code == 422, (raw, r.text)


def test_responses_refuse_a_float_identifier():
    """A float in a response model means precision may already be lost."""
    base = dict(id=1, created_at=None, source_received_at=None, source_sender="", source_subject="",
                customer="", request_type="", service_flow="", work_queue="", review_status="",
                confidence_score=0, conversation_key="", case_id=None, attachment_count=0)
    fields = set(WorkItemSummaryOut.model_fields)
    data = {k: v for k, v in base.items() if k in fields}
    data.update({k: "" for k in fields if k not in data and k not in ("matched_load_id", "row_revision")})
    with pytest.raises(ValidationError):
        WorkItemSummaryOut(**data, matched_load_id=float(TARGET))
    assert WorkItemSummaryOut(**data, matched_load_id=TARGET).model_dump(mode="json")["matched_load_id"] == str(TARGET)
