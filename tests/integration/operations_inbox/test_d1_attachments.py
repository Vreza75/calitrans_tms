"""Synthetic CASE-005, actual queue, insertion, signed API and isolated disks."""
import multiprocessing
import os
import shutil
from datetime import timedelta
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from tests.auth_support import session_client
from tests.integration.operations_inbox import harness


def _independent_worker(root, objects):
    """A fresh interpreter knows only the queue and simulated remote store."""
    import db_client
    from services import object_storage, operations_attachment_service
    from workers import inbox_handlers

    store = Mock(bucket="inbox")
    store.get.side_effect = objects.get
    with (harness.scratch_database(harness.require_scratch_database_url()),
          patch.object(operations_attachment_service, "DOCUMENT_STORAGE_DIR", root),
          patch.object(object_storage, "supabase_store", return_value=store)):
        payload = db_client.read_df("select payload from worker_jobs where status='processing'").iloc[0, 0]
        assert inbox_handlers.handle_inbox_process_message(payload) == (True, "")
        store.get.assert_called_once()
        # Exit after INSERT, before the processor can record completion.


@pytest.mark.skipif(not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"), reason="requires disposable PostgreSQL")
def test_attachment_survives_both_filesystems(tmp_path, monkeypatch, accounts):
    import db_client
    from api.main import app
    from repositories import worker_job_repo as jobs
    from application.auth.models import Role
    from application.work_items.queries import get_attachment_summary
    from services import email_client, object_storage, operations_attachment_service
    from workers import inbox_handlers

    url = harness.require_scratch_database_url()
    harness.reset_scratch_schema(url)
    message = harness.load_fixture("CASE-005").message
    original = message["attachments"][0]["content"]
    monkeypatch.setattr(email_client, "fetch_operations_email_sync", lambda **kw: [message])
    monkeypatch.setattr(email_client, "get_last_operations_email_sync_diagnostics", lambda: {})
    objects = {}

    def request(method, url, **kw):
        if "/bucket/" in url:
            return Mock(status_code=200, json=lambda: {"id": "inbox", "public": False})
        key = url.split("/inbox/")[1]
        if method == "POST":
            assert kw["headers"]["x-upsert"] == "false"
            objects.setdefault(key, kw["data"])
            return Mock(status_code=200)
        return Mock(status_code=200 if key in objects else 404, content=objects.get(key))

    store = object_storage.SupabaseObjectStore("https://fake.invalid", "inbox", "synthetic", session=Mock(request=Mock(side_effect=request)))
    monkeypatch.setattr(object_storage, "supabase_store", lambda: store)
    monkeypatch.setattr(object_storage, "configured_backend", lambda: "supabase")

    enqueue = jobs.enqueue_job

    def checked_enqueue(**kwargs):
        assert list(objects.values()) == [original]
        assert store.session.request.call_args.args[0] == "GET"
        assert "/object/authenticated/" in store.session.request.call_args.args[1]
        return enqueue(**kwargs)

    monkeypatch.setattr(jobs, "enqueue_job", checked_enqueue)

    def host(name):
        root = tmp_path / name
        root.mkdir()
        monkeypatch.setattr(operations_attachment_service, "DOCUMENT_STORAGE_DIR", root)
        return root

    with harness.scratch_database(url):
        print(db_client.read_df("select current_setting('server_version'), pg_encoding_to_char(encoding) "
                                "from pg_database where datname=current_database()").to_string(index=False))
        producer = host("producer")
        result = inbox_handlers._fetch_and_enqueue_inbox_messages()
        assert result["enqueued"] == 1, (result["error"], result["error_messages"])
        with db_client.transaction() as conn:
            first = jobs.claim_next_job(conn, max_attempts=3)
        assert first["job_type"] == "inbox.process_message"
        assert list(objects.values()) == [original]
        assert "content" not in first["payload"]["pre_saved_attachments"][0]
        shutil.rmtree(producer)
        worker = host("worker")
        process = multiprocessing.get_context("spawn").Process(target=_independent_worker, args=(worker, objects))
        process.start()
        process.join(45)
        if process.is_alive():
            process.kill()
            process.join()
        assert process.exitcode == 0
        shutil.rmtree(worker)
        assert len(db_client.read_df("select id from order_intake")) == 1
        with db_client.transaction() as conn:
            assert jobs.reclaim_stuck_processing(conn, older_than=timedelta(0), max_attempts=3)
            current = jobs.claim_next_job(conn, max_attempts=3)
            assert current["attempt_count"] == 2
            assert not jobs.mark_completed(conn, first["id"], claimed_at=first["claimed_at"], attempt_count=1)
        retry = host("retry")
        assert inbox_handlers.handle_inbox_process_message(current["payload"]) == (True, "")
        with db_client.transaction() as conn:
            assert jobs.mark_completed(conn, current["id"], claimed_at=current["claimed_at"], attempt_count=2)
        shutil.rmtree(retry)
        host("reader")
        rows = db_client.read_df("select id from order_intake")
        assert len(rows) == 1
        item = int(rows.iloc[0, 0])
        ref = get_attachment_summary(item).current[0].attachment_ref
        path = f"/api/v1/attachments/{ref}/content?work_item_id={item}"
        client = session_client(accounts, raise_server_exceptions=False)
        summary = client.get(f"/api/v1/work-items/{item}/attachments")
        assert summary.status_code == 200 and ref in summary.text
        assert "inbox-v1:" not in summary.text and "file_path" not in summary.text
        response = client.get(path)
        assert response.status_code == 200, response.text[:100]
        assert response.content == original
        assert response.headers["content-type"] == "application/pdf"
        assert response.headers["cache-control"] == "private, no-store"
        assert db_client.read_df("select id from documents").empty
        store.session.reset_mock()
        assert TestClient(app).get(path).status_code == 401
        accounting = session_client(accounts, email="accounts@synthetic.invalid", role=Role.ACCOUNTING)
        assert accounting.get(path).status_code == 403
        assert client.get(path + "0").status_code == 404
        store.session.request.assert_not_called()
        assert list(objects.values()) == [original]
        key = next(iter(objects))
        objects[key] = b"corrupt"
        assert client.get(path).status_code == 503
        objects.clear()
        assert client.get(path).status_code == 503
