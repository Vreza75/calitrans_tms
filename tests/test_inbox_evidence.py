"""D1 contract checks. Synthetic bytes and transport only."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from unittest.mock import Mock

import pandas as pd
import pytest

from application.work_items import queries
from repositories import inbox_repo
from services import inbox_evidence as evidence, object_storage as storage
from workers.inbox_handlers import handle_inbox_process_message

PART = {"filename": "Original name.txt", "content_type": "text/plain", "content": b"synthetic evidence"}


@pytest.fixture
def bucket(monkeypatch):
    objects = {}
    client = Mock(bucket="private")
    client.get.side_effect = objects.get
    client.put_if_absent.side_effect = objects.setdefault
    monkeypatch.setattr(storage, "supabase_store", lambda: client)
    monkeypatch.setattr(storage, "configured_backend", lambda: "supabase")
    return client, objects


@pytest.mark.parametrize("metadata", [
    {"id": "private", "public": True}, {"id": "other", "public": False},
    {"id": "private"}, {"id": "private", "public": 0}, None, ValueError(),
])
def test_private_configuration_fails_closed(metadata):
    http = Mock()
    http.request.return_value.status_code = 200
    if isinstance(metadata, Exception):
        http.request.return_value.json.side_effect = metadata
    else:
        http.request.return_value.json.return_value = metadata
    store = storage.SupabaseObjectStore("https://fake.invalid", "private", "fake", session=http)
    with pytest.raises(storage.StorageNotConfigured):
        store.require_private_bucket()
    assert http.request.call_args.args == ("GET", "https://fake.invalid/storage/v1/bucket/private")
    assert http.request.call_args.kwargs["allow_redirects"] is False


def test_no_local_only_durability(monkeypatch):
    monkeypatch.setattr(storage, "configured_backend", lambda: "local")
    assert evidence.persist({}, "m") == []
    with pytest.raises(storage.StorageNotConfigured):
        evidence.persist({"attachments": [PART]}, "m")


@pytest.mark.parametrize("outcome", [None, b"wrong", PART["content"]])
def test_lost_acknowledgement_requires_exact_readback(bucket, outcome):
    store, objects = bucket

    def lost(key, data):
        if outcome:
            objects[key] = outcome
        raise storage.StorageError("lost response")

    store.put_if_absent.side_effect = lost
    if outcome == PART["content"]:
        item, = evidence.persist({"attachments": [PART]}, "m")
        assert evidence.read(item["file_path"]) == outcome
    else:
        with pytest.raises(storage.StorageError):
            evidence.persist({"attachments": [PART]}, "m")


def test_concurrent_retry_is_stable_and_never_overwrites(bucket):
    _, objects = bucket
    message = {"attachments": [PART]}
    with ThreadPoolExecutor(2) as pool:
        first, retry = pool.map(lambda _: evidence.persist(message, "m")[0], range(2))
    assert first == retry and len(objects) == 1
    assert first["original_filename"] == PART["filename"]
    assert "content" not in first
    other, = evidence.persist(message, "other")
    assert other["file_path"] != first["file_path"]
    key = next(iter(objects))
    objects[key] = b"already present"
    with pytest.raises(storage.StorageError):
        evidence.persist(message, "m")
    assert objects[key] == b"already present"


@pytest.mark.parametrize("change", ["bucket", "binding", "hash", "message", "index", "count", "missing", "corrupt"])
def test_worker_refuses_before_insertion(bucket, change, monkeypatch):
    from services import operations_inbox_service

    _, objects = bucket
    items = evidence.persist({"attachments": [PART]}, "m")
    payload = {"message": {"message_id": "m"}, "pre_saved_attachments": items, "inbox_evidence_count": 1}
    if change == "bucket":
        items[0]["file_path"] = items[0]["file_path"].replace("private", "other")
    elif change == "binding":
        items[0]["original_filename"] = "other.txt"
    elif change == "hash":
        items[0]["content_sha256"] = "0" * 64
    elif change == "message":
        payload["message"]["message_id"] = "foreign"
    elif change == "index":
        items[0]["attachment_index"] = 2
    elif change == "count":
        items.clear()
    elif change == "missing":
        objects.clear()
    else:
        objects[next(iter(objects))] = b"corrupt"
    insert = Mock()
    monkeypatch.setattr(operations_inbox_service, "_insert_operations_email_message", insert)
    assert handle_inbox_process_message(payload) == (False, evidence.UNAVAILABLE)
    insert.assert_not_called()


def test_copied_reference_rejected_even_on_an_existing_item(bucket, monkeypatch):
    from application.exceptions import NotFoundError

    store, _ = bucket
    item, = evidence.persist({"attachments": [PART]}, "m")
    row = {"id": 2, "source_message_id": "other", "parsed_data": {"_operations_attachments": [deepcopy(item)]}}
    monkeypatch.setattr(inbox_repo, "load_operations_inbox_record", lambda _: pd.DataFrame([row]))
    store.reset_mock()
    with pytest.raises(NotFoundError):
        queries.get_attachment_content(2, queries.attachment_ref(item["file_path"]))
    store.get.assert_not_called()


def test_legacy_local_integrity_and_missing_file(tmp_path, monkeypatch, accounts):
    import hashlib

    from tests.auth_support import session_client

    path = tmp_path / "old.txt"
    path.write_bytes(b"old")
    item = {"filename": "old.txt", "content_type": "text/plain", "file_path": str(path),
            "content_sha256": hashlib.sha256(b"old").hexdigest()}
    row = {"id": 1, "parsed_data": {"_operations_attachments": [item]}}
    monkeypatch.setattr(inbox_repo, "load_operations_inbox_record", lambda _: pd.DataFrame([row]))
    client = session_client(accounts)
    url = f"/api/v1/attachments/{queries.attachment_ref(str(path))}/content?work_item_id=1"
    assert client.get(url).content == b"old"
    path.write_bytes(b"bad")
    assert client.get(url).status_code == 503
    path.unlink()
    assert client.get(url).status_code == 503
    assert handle_inbox_process_message({"pre_saved_attachments": [item]}) == (False, evidence.UNAVAILABLE)


def test_partial_upload_retry_and_official_document_separation(bucket):
    from services.operations_attachment_service import attach_saved_operations_file_to_load

    _, objects = bucket
    message = {"attachments": [PART, dict(PART, content=b"")]}
    with pytest.raises(storage.StorageError):
        evidence.persist(message, "m")
    assert list(objects.values()) == [PART["content"]]
    message["attachments"][1]["content"] = b"second"
    items = evidence.persist(message, "m")
    assert len(objects) == len(items) == 2
    assert len(set(i["file_path"] for i in items)) == 2
    result = attach_saved_operations_file_to_load(load_id=1, attachment=items[0])
    assert result["attached"] is False and "separately" in result["error"]


def test_missing_part_bytes_or_truncation_never_reaches_storage(bucket):
    store, _ = bucket
    with pytest.raises(storage.StorageError):
        evidence.persist({"attachments": [dict(PART, size_bytes=500)]}, "m")
    store.put_if_absent.assert_not_called()


def test_private_check_required_on_both_access_paths(bucket):
    store, _ = bucket
    item, = evidence.persist({"attachments": [PART]}, "m")
    store.reset_mock()
    store.require_private_bucket.side_effect = storage.StorageNotConfigured("private bucket required")
    with pytest.raises(storage.StorageError):
        evidence.persist({"attachments": [PART]}, "m")
    with pytest.raises(storage.StorageError):
        evidence.read(item["file_path"])
    store.get.assert_not_called()
    store.put_if_absent.assert_not_called()
