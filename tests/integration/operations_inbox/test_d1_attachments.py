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


pytestmark = pytest.mark.skipif(not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"), reason="requires disposable PostgreSQL")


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


def test_attachment_survives_both_filesystems(tmp_path, monkeypatch, accounts):
    monkeypatch.setenv("INBOX_D1_ENABLED", "true")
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


@pytest.mark.parametrize("scenario", ["outage", "uid_reset", "missing_uid", "local", "exhausted"])
def test_blocked_mail_survives_window(monkeypatch, scenario):
    import hashlib
    import json
    from email.message import EmailMessage
    from sqlalchemy import text
    import db_client
    from repositories import worker_job_repo as jobs
    from services import email_client, object_storage
    from workers import inbox_handlers, processor

    url = harness.require_scratch_database_url()
    harness.reset_scratch_schema(url)
    monkeypatch.setenv("INBOX_D1_ENABLED", "true")
    account = {"email": "synthetic@example.invalid", "password": "private-password"}
    monkeypatch.setattr(email_client, "_operations_email_accounts", lambda: [account])
    settings = {"OPERATIONS_EMAIL_PER_ACCOUNT_LIMIT": "1", "OPERATIONS_EMAIL_SCAN_WINDOW": "1"}
    monkeypatch.setattr(email_client, "get_setting", lambda k, default=None: settings.get(k, default))
    original = EmailMessage()
    original["Subject"] = f"synthetic subject {scenario}"
    original["From"] = "sender@example.invalid"
    source = f"{scenario}@example.invalid"
    original["Message-ID"] = f"<{source}>"
    original.set_content("confidential body")
    original.add_attachment(b"synthetic attachment", maintype="application", subtype="pdf", filename="test.pdf")
    raw = original.as_bytes()
    mail = Mock()
    mail.select.return_value = ("OK", [b"1"])
    mail.response.return_value = ("UIDVALIDITY", [b"99"])
    mail.search.return_value = ("OK", [b"1"])
    suffix = b")" if scenario == "missing_uid" else b" UID 321)"
    mail.fetch.return_value = ("OK", [(b"1 (BODY[] {100}", raw), suffix])
    mail.uid.return_value = ("OK", [(b"7 (UID 321 BODY[] {100}", raw), b")"])
    monkeypatch.setattr(email_client.imaplib, "IMAP4_SSL", lambda *a, **kw: mail)
    store = Mock(bucket="private")
    objects = {}
    store.get.side_effect = objects.get
    store.put_if_absent.side_effect = object_storage.StorageError("private diagnostics")
    monkeypatch.setattr(object_storage, "supabase_store", lambda: store)
    monkeypatch.setattr(object_storage, "configured_backend", lambda: "local" if scenario == "local" else "supabase")

    def claim():
        with db_client.transaction() as conn:
            return jobs.claim_next_job(conn, max_attempts=processor.MAX_ATTEMPTS)

    def run(job):
        ok, error = processor.JOB_HANDLERS[job["job_type"]](job["payload"])
        return processor._outcome(job, success=ok, error=error)

    with harness.scratch_database(url):
        for _ in range(2):
            ok, error = inbox_handlers.handle_inbox_sync({})
            assert not ok and "inbox.recover_attachment" in error, error
        with db_client.transaction() as conn:
            row = conn.execute(text("select * from worker_jobs where aggregate_id=:digest"),
                               {"digest": hashlib.sha256(source.encode()).hexdigest()}).mappings().one()
        assert row.job_type == "inbox.recover_attachment"
        assert row.created_at and row.payload["last_seen"] and row.payload["failure"]
        assert row.payload["identity"]["validity"] == "99"
        for secret in ("private", "confidential", "synthetic", "example.invalid", "test.pdf"):
            assert secret not in json.dumps(row.payload)

        def intake_count():
            with db_client.transaction() as conn:
                return conn.execute(text("select count(*) from order_intake where source_message_id=:source"),
                                    {"source": source}).scalar_one()

        assert intake_count() == 0
        if scenario in ("missing_uid", "local"):
            assert row.status == "failed" and row.last_error and claim() is None
            mail.uid.assert_not_called()
            return
        assert row.status == "pending"
        job = claim()
        if scenario == "uid_reset":
            mail.response.return_value = ("UIDVALIDITY", [b"100"])
            assert run(job) == "failed" and claim() is None
            mail.uid.assert_not_called()
            return
        if scenario == "exhausted":
            for attempt in range(1, processor.MAX_ATTEMPTS + 1):
                assert job["attempt_count"] == attempt
                if attempt == processor.MAX_ATTEMPTS:
                    assert run(job) == "failed" and claim() is None
                    break
                assert run(job) == "retrying"
                with db_client.transaction() as conn:
                    conn.execute(text("update worker_jobs set available_at=now() where id=:id"), {"id": row.id})
                job = claim()
            assert not inbox_handlers.handle_inbox_sync({})[0] and claim() is None
            with db_client.transaction() as conn:
                assert jobs.retry_job(conn, row.id, reset_attempts=True)
            job = claim()
        mail.search.return_value = ("OK", [b"1 2"])
        mail.fetch.return_value = ("OK", [(b"2 (UID 322 BODY[] {60}", b"Message-ID: <later@invalid>\r\n\r\nnew"), b")"])
        newer = email_client.fetch_operations_email_sync(limit=1, capture_identity=True)
        assert len(newer) == 1 and newer[0]["_imap_identity"]["uid"] == "322"
        mail.search.reset_mock()
        store.put_if_absent.side_effect = objects.setdefault
        assert run(job) == "completed"
        mail.search.assert_not_called()
        mail.uid.assert_called_with("FETCH", "321", "(UID BODY.PEEK[])")
        assert inbox_handlers.handle_attachment_recovery(job["payload"]) == (True, "")
        process = claim()
        assert process["job_type"] == "inbox.process_message" and run(process) == "completed"
        assert claim() is None and intake_count() == 1
        assert list(objects.values()) == [b"synthetic attachment"]


def test_default_scheduled_jobs_use_master_local_pipeline(tmp_path, monkeypatch):
    import db_client
    from repositories import worker_job_repo as jobs
    from services import email_client, object_storage, operations_attachment_service
    from workers import inbox_handlers, processor

    url = harness.require_scratch_database_url()
    harness.reset_scratch_schema(url)
    monkeypatch.delenv("INBOX_D1_ENABLED", raising=False)
    store = Mock(side_effect=AssertionError("D1 is disabled"))
    monkeypatch.setattr(object_storage, "supabase_store", store)
    monkeypatch.setattr(operations_attachment_service, "operations_attachment_storage_dir", lambda: tmp_path)
    messages = [
        dict(harness.load_fixture("CASE-005").message, message_id="local@invalid", subject="Local test"),
        dict(harness.load_fixture("CASE-005").message, message_id="ordinary@invalid", subject="Ordinary test",
             attachments=[]),
    ]
    monkeypatch.setattr(email_client, "fetch_operations_email_sync", lambda **kw: messages)
    monkeypatch.setattr(email_client, "get_last_operations_email_sync_diagnostics", lambda: {})
    with harness.scratch_database(url):
        assert inbox_handlers._fetch_and_enqueue_inbox_messages()["enqueued"] == 2
        for _ in messages:
            with db_client.transaction() as conn:
                job = jobs.claim_next_job(conn, max_attempts=processor.MAX_ATTEMPTS)
            assert job["job_type"] == "inbox.process_message"
            assert "inbox_evidence_count" not in job["payload"]
            if job["aggregate_id"] == "local@invalid":
                path, = tmp_path.iterdir()
                assert path.read_bytes() == messages[0]["attachments"][0]["content"]
                path.unlink()  # synthetic ephemeral producer only
            assert inbox_handlers.handle_inbox_process_message(job["payload"]) == (True, "")
            assert processor._outcome(job, success=True, error="") == "completed"
        assert len(db_client.read_df("select id from order_intake where source_message_id in "
                                     "('local@invalid', 'ordinary@invalid')")) == 2
        store.assert_not_called()
