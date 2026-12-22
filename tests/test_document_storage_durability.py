"""ATTACH-DURABILITY-01: durable document storage (local or private
Supabase bucket), recovering finalize and authorized content reads.

No network and no live bucket: FakeSupabaseStorage is a deterministic,
in-process simulation of the Storage REST endpoints this code uses
(upload without upsert, authenticated download), with scriptable faults.
PostgreSQL tests run only against MIGRATION_TEST_DATABASE_URL (a
disposable database) with synthetic data.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from unittest import mock

import pytest
import requests

import config
from application.auth.models import Role
from tests.auth_support import human_actor
from services import object_storage
from services.object_storage import InvalidReference, LocalObjectStore, StorageError, SupabaseObjectStore

MIGRATION_TEST_DATABASE_URL = os.environ.get("MIGRATION_TEST_DATABASE_URL")
BUCKET = "tms-documents"
SECRET = "sb_secret_TESTONLY_not_a_real_key"
PDF = b"%PDF-1.4 SYNTHETIC-CALITRANS-QA:: attach-durability-01\n%%EOF\n"
DISPATCHER = human_actor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER)


@pytest.fixture(autouse=True)
def _current_accounts(accounts):
    """LC-01B.1: each test actor is a human session whose current account
    is active and holds the same role."""
    accounts.register(DISPATCHER)
    return accounts

SYNTHETIC_LOAD_ID = 990101
OTHER_LOAD_ID = 990102


# --- deterministic Supabase Storage simulation -------------------------------------

class _Response:
    def __init__(self, status_code: int, body: bytes | dict = b""):
        self.status_code = status_code
        self.content = json.dumps(body).encode() if isinstance(body, dict) else body
        self.text = self.content.decode("latin-1")


class FakeSupabaseStorage:
    """Objects keyed by (bucket, key). faults: a list consumed one per
    request - None (normal), "connect" (no request reached the server),
    "503", or "lost_response" (the server performed the request, then the
    response was lost - an ambiguous result)."""

    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.faults: list[str | None] = []
        self.calls: list[dict] = []

    def request(self, method, url, timeout=None, headers=None, data=None, allow_redirects=True):
        self.calls.append({"method": method, "url": url, "timeout": timeout, "headers": dict(headers or {})})
        assert timeout is not None, "every request needs an explicit timeout"
        assert allow_redirects is False, "storage requests must never follow redirects"
        fault = self.faults.pop(0) if self.faults else None
        if fault == "connect":
            raise requests.ConnectionError("simulated connection failure")
        if fault == "503":
            return _Response(503, {"statusCode": "503", "error": "unavailable"})
        response = self._serve(method, url, headers or {}, data)
        if fault == "lost_response":
            raise requests.Timeout("simulated lost response")
        return response

    def _serve(self, method, url, headers, data):
        assert headers.get("apikey") == headers.get("Authorization", "").removeprefix("Bearer ")
        path = url.split("/storage/v1/object/", 1)[1]
        if method == "POST":
            assert headers.get("x-upsert") == "false", "uploads must never overwrite"
            bucket, _, key = path.partition("/")
            if (bucket, key) in self.objects:
                return _Response(400, {"statusCode": "409", "error": "Duplicate", "message": "The resource already exists"})
            self.objects[(bucket, key)] = bytes(data)
            return _Response(200, {"Key": f"{bucket}/{key}"})
        if method == "GET":
            assert path.startswith("authenticated/")
            bucket, _, key = path.removeprefix("authenticated/").partition("/")
            if (bucket, key) not in self.objects:
                return _Response(400, {"statusCode": "404", "error": "not_found", "message": "Object not found"})
            return _Response(200, self.objects[(bucket, key)])
        return _Response(405)


@pytest.fixture
def fake_supabase():
    return FakeSupabaseStorage()


def _store(fake, **kwargs) -> SupabaseObjectStore:
    return SupabaseObjectStore(
        base_url="https://example.invalid", bucket=BUCKET, secret_key=SECRET, session=fake, sleep=lambda s: None, **kwargs
    )


@pytest.fixture
def settings(monkeypatch, tmp_path):
    """Storage settings for one test, plus an isolated storage root."""
    import services.document_storage_service as storage

    values: dict[str, str] = {"DOCUMENT_STORAGE_BACKEND": "local"}
    original = config.get_secret
    monkeypatch.setattr(config, "get_secret", lambda name, default=None: values.get(name, original(name, default)))
    root = tmp_path / "storage-root"
    monkeypatch.setattr(storage, "DOCUMENT_STORAGE_DIR", str(root))
    values["_root"] = str(root)
    return values


@pytest.fixture
def supabase_backend(settings, monkeypatch, fake_supabase):
    settings.update(
        DOCUMENT_STORAGE_BACKEND="supabase",
        DOCUMENT_STORAGE_BUCKET=BUCKET,
        SUPABASE_URL="https://example.invalid",
        SUPABASE_STORAGE_SECRET_KEY=SECRET,
    )
    monkeypatch.setattr(object_storage, "supabase_store", lambda: _store(fake_supabase))
    return fake_supabase


class _Upload:
    def __init__(self, name: str, data: bytes):
        self.name, self._data = name, data

    def seek(self, pos):
        pass

    def read(self):
        return self._data


def _stage(data: bytes = PDF, name: str = "pod.pdf", load_id: int = 1):
    from services.document_storage_service import stage_upload

    staging, reference, _, checksum = stage_upload(_Upload(name, data), load_id=load_id)
    return {"staging_relative_path": staging, "final_storage_key": reference, "expected_checksum": checksum}


def _staged_file(settings, staged) -> Path:
    return Path(settings["_root"]) / staged["staging_relative_path"]


def _key(staged) -> tuple[str, str]:
    bucket, _, key = staged["final_storage_key"].removeprefix("supabase:").partition("/")
    return bucket, key


# --- object storage: Supabase client ------------------------------------------------

def test_upload_sends_no_upsert_with_timeout_and_matching_key_headers(fake_supabase):
    assert _store(fake_supabase).put_if_absent("documents/a.pdf", PDF) == "created"
    call = fake_supabase.calls[0]
    assert call["headers"]["x-upsert"] == "false" and call["timeout"] == (5.0, 30.0)
    assert fake_supabase.objects[(BUCKET, "documents/a.pdf")] == PDF


def test_duplicate_object_is_reported_and_never_overwritten(fake_supabase):
    fake_supabase.objects[(BUCKET, "documents/a.pdf")] = b"original"
    assert _store(fake_supabase).put_if_absent("documents/a.pdf", PDF) == "exists"
    assert fake_supabase.objects[(BUCKET, "documents/a.pdf")] == b"original"


def test_transient_failures_are_retried_within_the_bound(fake_supabase):
    sleeps = []
    fake_supabase.faults = ["connect", "503"]
    store = SupabaseObjectStore(
        base_url="https://example.invalid", bucket=BUCKET, secret_key=SECRET, session=fake_supabase, sleep=sleeps.append
    )
    assert store.put_if_absent("documents/a.pdf", PDF) == "created"
    assert len(fake_supabase.calls) == 3 and sleeps == [0.5, 1.0]


def test_persistent_failure_stops_after_the_bound_without_leaking_secrets(fake_supabase):
    fake_supabase.faults = ["connect"] * 10
    with pytest.raises(StorageError) as raised:
        _store(fake_supabase).put_if_absent("documents/a.pdf", PDF)
    assert len(fake_supabase.calls) == 3
    assert SECRET not in str(raised.value) and "example.invalid" not in str(raised.value)


def test_ambiguous_upload_result_resolves_to_exists_on_retry(fake_supabase):
    fake_supabase.faults = ["lost_response"]  # stored, but the response never arrived
    assert _store(fake_supabase).put_if_absent("documents/a.pdf", PDF) == "exists"
    assert fake_supabase.objects[(BUCKET, "documents/a.pdf")] == PDF


def test_missing_object_reads_as_none(fake_supabase):
    assert _store(fake_supabase).get("documents/missing.pdf") is None


def test_unexpected_status_is_an_error_not_a_missing_object(fake_supabase):
    fake_supabase.request = lambda *a, **k: _Response(403, {"error": "unauthorized"})
    with pytest.raises(StorageError):
        _store(fake_supabase).get("documents/a.pdf")


# --- object storage: local backend and references ------------------------------------

def test_local_put_never_overwrites_an_existing_file(tmp_path):
    (tmp_path / "doc.pdf").write_bytes(b"original")
    assert LocalObjectStore(tmp_path).put_if_absent("doc.pdf", PDF) == "exists"
    assert (tmp_path / "doc.pdf").read_bytes() == b"original"
    assert not list(tmp_path.glob(".*.tmp"))


@pytest.mark.parametrize("reference", [
    "../outside.pdf", "/etc/passwd", ".staging/abc.staging", ".storage_owner", "sub/dir.pdf", "", "a\x00b",
])
def test_local_references_outside_the_root_or_hidden_are_refused(settings, reference):
    with pytest.raises(InvalidReference):
        object_storage.resolve_reference(reference, local_root=Path(settings["_root"]))


@pytest.mark.parametrize("reference", [
    "supabase:other-bucket/documents/a.pdf",
    "supabase:tms-documents/../a.pdf",
    "supabase:tms-documents/elsewhere/a.pdf",
    "supabase:tms-documents/documents/../../a.pdf",
    "supabase:tms-documents/documents/a b.pdf",
])
def test_supabase_references_outside_the_configured_bucket_and_prefix_are_refused(supabase_backend, settings, reference):
    with pytest.raises(InvalidReference):
        object_storage.resolve_reference(reference, local_root=Path(settings["_root"]))


def test_legacy_and_current_local_references_resolve_inside_the_root(settings, monkeypatch, tmp_path):
    root = Path(settings["_root"])
    root.mkdir(parents=True)
    for name in ("load_5_My File (1).pdf", "load_6_abc123_pod.pdf"):
        (root / name).write_bytes(PDF)
    monkeypatch.chdir(tmp_path)  # legacy rows hold a path relative to the app's working folder
    for reference in ("storage-root/load_5_My File (1).pdf", str(root / "load_5_My File (1).pdf"), "load_6_abc123_pod.pdf"):
        store, key = object_storage.resolve_reference(reference, local_root=root)
        assert store.get(key) == PDF


def test_default_backend_is_local_and_invalid_values_fail_closed(settings):
    settings.pop("DOCUMENT_STORAGE_BACKEND")
    assert object_storage.configured_backend() == "local"
    settings["DOCUMENT_STORAGE_BACKEND"] = "s3"
    with pytest.raises(object_storage.StorageNotConfigured):
        object_storage.configured_backend()


@pytest.mark.parametrize("missing", ["DOCUMENT_STORAGE_BUCKET", "SUPABASE_URL", "SUPABASE_STORAGE_SECRET_KEY"])
def test_supabase_store_fails_closed_without_complete_settings(settings, missing):
    settings.update(
        DOCUMENT_STORAGE_BACKEND="supabase", DOCUMENT_STORAGE_BUCKET=BUCKET,
        SUPABASE_URL="https://example.invalid", SUPABASE_STORAGE_SECRET_KEY=SECRET,
    )
    settings[missing] = ""
    with pytest.raises(object_storage.StorageNotConfigured) as raised:
        object_storage.supabase_store()
    assert SECRET not in str(raised.value)


# --- finalize: Supabase backend ------------------------------------------------------

def test_supabase_reference_uses_a_generated_ascii_key(supabase_backend, settings):
    staged = _stage(name="Proof of Delivery (1).PDF", load_id=7)
    bucket, key = _key(staged)
    assert bucket == BUCKET and key.startswith("documents/load_7_") and key.endswith(".pdf") and " " not in key


def test_finalize_uploads_and_removes_staging(supabase_backend, settings):
    from services.document_storage_service import finalize

    staged = _stage()
    assert finalize(**staged) == (True, "")
    assert supabase_backend.objects[_key(staged)] == PDF
    assert not _staged_file(settings, staged).exists()


def test_finalize_accepts_an_identical_existing_object(supabase_backend, settings):
    from services.document_storage_service import finalize

    staged = _stage()
    supabase_backend.objects[_key(staged)] = PDF
    assert finalize(**staged) == (True, "")


def test_finalize_refuses_a_different_existing_object_and_keeps_staging(supabase_backend, settings):
    from services.document_storage_service import finalize

    staged = _stage()
    supabase_backend.objects[_key(staged)] = b"someone else's bytes"
    success, error = finalize(**staged)
    assert success is False and "different checksum" in error
    assert supabase_backend.objects[_key(staged)] == b"someone else's bytes"
    assert _staged_file(settings, staged).exists()


def test_finalize_refuses_staged_bytes_that_do_not_match_their_checksum(supabase_backend, settings):
    from services.document_storage_service import finalize

    staged = _stage()
    _staged_file(settings, staged).write_bytes(b"tampered")
    success, error = finalize(**staged)
    assert success is False and "checksum" in error
    assert _key(staged) not in supabase_backend.objects


def test_network_outage_is_a_retryable_failure_then_succeeds(supabase_backend, settings):
    from services.document_storage_service import finalize

    staged = _stage()
    supabase_backend.faults = ["connect"] * 3
    success, error = finalize(**staged)
    assert success is False and "unavailable" in error
    assert _staged_file(settings, staged).exists()  # nothing lost
    assert finalize(**staged) == (True, "")


def test_ambiguous_upload_is_resolved_by_verifying_the_stored_object(supabase_backend, settings):
    from services.document_storage_service import finalize

    staged = _stage()
    supabase_backend.faults = [None, "lost_response"]  # existence check, then the upload's response is lost
    assert finalize(**staged) == (True, "")
    assert supabase_backend.objects[_key(staged)] == PDF


def test_recovery_after_upload_when_staging_is_already_gone(supabase_backend, settings):
    """The upload succeeded and staging was removed, then the app stopped
    before the database recorded the result. A re-run must succeed."""
    from services.document_storage_service import finalize

    staged = _stage()
    assert finalize(**staged) == (True, "")  # result never recorded
    assert not _staged_file(settings, staged).exists()
    assert finalize(**staged) == (True, "")


def test_nothing_staged_and_nothing_stored_is_a_controlled_failure(supabase_backend, settings):
    from services.document_storage_service import finalize

    staged = _stage()
    _staged_file(settings, staged).unlink()
    success, error = finalize(**staged)
    assert success is False and "Staged file not found" in error


def test_staging_reference_outside_the_staging_folder_is_refused(settings):
    from services.document_storage_service import finalize

    staged = _stage()
    staged["staging_relative_path"] = "../../etc/passwd"
    assert finalize(**staged)[0] is False


# --- finalize: local backend (default) -----------------------------------------------

def test_local_default_keeps_the_existing_key_format_and_finalizes(settings):
    from services.document_storage_service import finalize

    staged = _stage(load_id=3)
    assert staged["final_storage_key"].startswith("load_3_") and not staged["final_storage_key"].startswith("supabase:")
    assert finalize(**staged) == (True, "")
    assert (Path(settings["_root"]) / staged["final_storage_key"]).read_bytes() == PDF
    assert not _staged_file(settings, staged).exists()


def test_local_destination_appearing_before_the_store_is_never_overwritten(settings):
    """PR #36 P3-1: a different file landing at the destination after the
    existence check must not be replaced."""
    from services.document_storage_service import finalize

    staged = _stage()
    destination = Path(settings["_root"]) / staged["final_storage_key"]
    original_get = LocalObjectStore.get
    state = {"first": True}

    def get_then_race(self, key):
        result = original_get(self, key)
        if state["first"]:
            state["first"] = False
            destination.write_bytes(b"a different file")
        return result

    with mock.patch.object(LocalObjectStore, "get", get_then_race):
        success, error = finalize(**staged)
    assert success is False and "different checksum" in error
    assert destination.read_bytes() == b"a different file"


# --- upload command ---------------------------------------------------------------

def test_upload_is_refused_before_any_write_when_supabase_is_misconfigured(settings):
    from application.documents.commands import attach_load_document
    from application.exceptions import CommandFailedError

    settings.update(DOCUMENT_STORAGE_BACKEND="supabase", DOCUMENT_STORAGE_BUCKET=BUCKET)  # no URL or key
    # LC-01B.1-P2-02: the account pre-check runs before storage is touched.
    with mock.patch("db_client.transaction"), \
            mock.patch("repositories.document_repo.insert_pending_document") as insert:
        with pytest.raises(CommandFailedError):
            attach_load_document(actor=DISPATCHER, load_id=1, uploaded_file=_Upload("pod.pdf", PDF))
    insert.assert_not_called()
    staging = Path(settings["_root"]) / ".staging"
    assert not staging.exists() or not list(staging.glob("*.staging"))


# --- content query and API ----------------------------------------------------------

def test_content_requires_load_view_permission():
    from application.documents.queries import get_load_document_content
    from application.exceptions import AuthorizationError

    with mock.patch(
        "application.documents.queries.require_permission", side_effect=AuthorizationError("not allowed")
    ) as require, mock.patch("repositories.document_repo.get_document") as get_document:
        with pytest.raises(AuthorizationError):
            get_load_document_content(actor=DISPATCHER, load_id=1, document_id=2)
    from application.auth.permissions import Permission

    require.assert_called_once_with(DISPATCHER, Permission.LOAD_VIEW)
    get_document.assert_not_called()


def test_content_endpoint_sets_safe_headers_and_hides_the_reference(monkeypatch, accounts):
    from application.documents.queries import DocumentContent
    from tests.auth_support import session_client

    content = DocumentContent(document_id=2, filename='pod"; x=1.pdf', content_type="application/pdf", data=PDF)
    with mock.patch("api.routers.loads.get_load_document_content", return_value=content):
        response = session_client(accounts).get("/api/v1/loads/1/documents/2/content")
    assert response.status_code == 200 and response.content == PDF
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"] == 'inline; filename="pod_ x_1.pdf"'
    assert "supabase:" not in response.text


@pytest.mark.parametrize("error_name, status", [("NotFoundError", 404), ("ConflictError", 409), ("AuthorizationError", 403)])
def test_content_endpoint_maps_refusals(monkeypatch, accounts, error_name, status):
    import application.exceptions as exceptions
    from tests.auth_support import session_client

    error = getattr(exceptions, error_name)("refused")
    with mock.patch("api.routers.loads.get_load_document_content", side_effect=error):
        assert session_client(accounts).get("/api/v1/loads/1/documents/2/content").status_code == status


# --- PostgreSQL end to end -----------------------------------------------------------

from repositories.user_repo import lock_current_account as _REAL_LOCK_CURRENT_ACCOUNT  # noqa: E402


@pytest.mark.skipif(not MIGRATION_TEST_DATABASE_URL, reason="set MIGRATION_TEST_DATABASE_URL to a disposable PostgreSQL database")
class TestDurableDocumentsOnPostgres:
    @pytest.fixture(autouse=True)
    def _database(self, monkeypatch):
        import db_client
        from scripts.run_migrations import run as run_migrations

        url = MIGRATION_TEST_DATABASE_URL
        assert run_migrations(url) == 0
        original = db_client.get_secret
        monkeypatch.setattr(db_client, "get_secret", lambda n, d=None: url if n == "DATABASE_URL" else original(n, d))
        db_client._ENGINE_CACHE.pop(url, None)
        self._clean()
        # LC-01B.1: on PostgreSQL, the real account lock and a real synthetic
        # account row (replacing the unit tests' stand-in directory).
        from repositories import user_repo

        monkeypatch.setattr(user_repo, "lock_current_account", _REAL_LOCK_CURRENT_ACCOUNT)
        db_client.execute("delete from app_users where lower(email) = lower(:e)", {"e": DISPATCHER.actor})
        db_client.execute(
            "insert into app_users (id, email, display_name, password_hash, role) "
            "values (:i, :e, :e, 'not-a-login-hash', 'dispatcher')",
            {"i": DISPATCHER.account_id, "e": DISPATCHER.actor},
        )
        for load_id in (SYNTHETIC_LOAD_ID, OTHER_LOAD_ID):
            db_client.execute(
                "insert into loads (id, status, booking_number) values (:id, 'New', 'SYNTHETIC-CALITRANS-QA::DUR-01')",
                {"id": load_id},
            )
        yield
        self._clean()
        db_client._ENGINE_CACHE.pop(url, None)

    @staticmethod
    def _clean():
        import db_client

        db_client.execute("delete from documents where load_id in (:a, :b)", {"a": SYNTHETIC_LOAD_ID, "b": OTHER_LOAD_ID})
        db_client.execute("delete from outbox_events", {})
        db_client.execute("delete from domain_events where aggregate_type = 'document'", {})
        db_client.execute("delete from loads where id in (:a, :b)", {"a": SYNTHETIC_LOAD_ID, "b": OTHER_LOAD_ID})

    @staticmethod
    def _row(document_id: int) -> dict:
        import db_client

        return db_client.read_records(
            "select d.status, d.file_path, e.status as event_status from documents d "
            "join outbox_events e on e.idempotency_key = 'document_finalize:' || d.id where d.id = :id",
            {"id": document_id},
        )[0]

    @staticmethod
    def _insert_document(file_path: str, filename: str, checksum: str | None) -> int:
        from sqlalchemy import text

        from db_client import transaction

        with transaction() as conn:
            return conn.execute(
                text(
                    "insert into documents (load_id, document_type, filename, file_path, source, status, checksum) "
                    "values (:load, 'load_pdf', :filename, :path, 'legacy', 'available', :checksum) returning id"
                ),
                {"load": SYNTHETIC_LOAD_ID, "filename": filename, "path": file_path, "checksum": checksum},
            ).scalar_one()

    def _attach(self, name="pod.pdf", data=PDF, load_id=SYNTHETIC_LOAD_ID, finalize_now=True):
        from application.documents import commands

        if finalize_now:
            return commands.attach_load_document(actor=DISPATCHER, load_id=load_id, uploaded_file=_Upload(name, data))
        with mock.patch.object(commands, "_finalize_on_this_host", lambda document_id: None):
            return commands.attach_load_document(actor=DISPATCHER, load_id=load_id, uploaded_file=_Upload(name, data))

    def test_upload_and_read_back_through_the_private_bucket(self, supabase_backend, settings):
        from application.documents.queries import get_load_document_content

        document_id = self._attach()
        row = self._row(document_id)
        assert (row["status"], row["event_status"]) == ("available", "delivered")
        assert row["file_path"].startswith("supabase:tms-documents/documents/")
        content = get_load_document_content(actor=DISPATCHER, load_id=SYNTHETIC_LOAD_ID, document_id=document_id)
        assert (content.data, content.content_type, content.filename) == (PDF, "application/pdf", "pod.pdf")

    def test_crash_after_remote_upload_before_status_commit_recovers_without_staging(self, supabase_backend, settings):
        """Remote upload succeeded and staging was removed, then the app
        stopped before the outbox result and document status committed."""
        import db_client
        from db_client import transaction
        from repositories import outbox_repo
        from services import outbox_processor
        from services.document_storage_service import storage_owner_id

        document_id = self._attach(finalize_now=False)
        key = f"document_finalize:{document_id}"
        with transaction() as conn:
            claimed = outbox_repo.claim_pending_by_key(conn, key, owned_by=storage_owner_id())
        assert outbox_processor._EVENT_HANDLERS["document.file.finalize"](claimed["payload"])[0] is True
        assert not list((Path(settings["_root"]) / ".staging").glob("*.staging"))
        assert self._row(document_id)["status"] == "pending"  # the crash: nothing recorded

        db_client.execute("update outbox_events set claimed_at = now() - interval '1 hour' where idempotency_key = :k", {"k": key})
        with transaction() as conn:
            outbox_repo.reclaim_stuck_processing(conn, older_than=outbox_processor.RECLAIM_STALE_AFTER)
        outbox_processor.process_host_local_pending()

        row = self._row(document_id)
        assert (row["status"], row["event_status"]) == ("available", "delivered")
        assert len(supabase_backend.objects) == 1  # stored once, never re-uploaded over

    def test_retrieval_enforces_document_ownership_and_availability(self, supabase_backend, settings):
        import db_client
        from application.documents.queries import get_load_document_content
        from application.exceptions import ConflictError, NotFoundError

        document_id = self._attach()
        with pytest.raises(NotFoundError, match="not found for this load"):  # another load's document is not revealed
            get_load_document_content(actor=DISPATCHER, load_id=OTHER_LOAD_ID, document_id=document_id)
        with pytest.raises(NotFoundError):
            get_load_document_content(actor=DISPATCHER, load_id=SYNTHETIC_LOAD_ID, document_id=999999999)
        db_client.execute("update documents set status = 'pending' where id = :id", {"id": document_id})
        with pytest.raises(ConflictError):
            get_load_document_content(actor=DISPATCHER, load_id=SYNTHETIC_LOAD_ID, document_id=document_id)

    def test_tampered_stored_bytes_are_refused(self, supabase_backend, settings):
        from application.documents.queries import get_load_document_content
        from application.exceptions import CommandFailedError

        document_id = self._attach()
        (bucket_key,) = supabase_backend.objects
        supabase_backend.objects[bucket_key] = b"tampered"
        with pytest.raises(CommandFailedError):
            get_load_document_content(actor=DISPATCHER, load_id=SYNTHETIC_LOAD_ID, document_id=document_id)

    def test_existing_local_documents_stay_readable_after_the_default_changes(self, supabase_backend, settings, monkeypatch, tmp_path):
        """Rows from before this change: the Phase 6B key format with a
        checksum, and the pre-Phase-6B root-prefixed path with none."""
        import db_client
        from application.documents.queries import get_load_document_content

        root = Path(settings["_root"])
        root.mkdir(parents=True, exist_ok=True)
        (root / "load_990101_abc_pod.pdf").write_bytes(PDF)
        (root / "load_990101_Old Scan.pdf").write_bytes(PDF)
        monkeypatch.chdir(tmp_path)
        rows = [
            ("load_990101_abc_pod.pdf", hashlib.sha256(PDF).hexdigest()),
            ("storage-root/load_990101_Old Scan.pdf", None),
        ]
        for file_path, checksum in rows:
            document_id = self._insert_document(file_path, "legacy.pdf", checksum)
            content = get_load_document_content(actor=DISPATCHER, load_id=SYNTHETIC_LOAD_ID, document_id=document_id)
            assert content.data == PDF

    def test_local_document_missing_on_this_host_is_not_found(self, settings):
        import db_client
        from application.documents.queries import get_load_document_content
        from application.exceptions import NotFoundError

        document_id = self._insert_document("load_990101_gone.pdf", "gone.pdf", None)
        assert db_client.read_records("select count(*) as n from documents where id = :id", {"id": document_id})[0]["n"] == 1
        with pytest.raises(NotFoundError, match="not available on this server"):
            get_load_document_content(actor=DISPATCHER, load_id=SYNTHETIC_LOAD_ID, document_id=document_id)

    def test_adjacent_bigint_documents_preserve_identity_over_http(self, settings, monkeypatch, accounts):
        import hashlib
        from pathlib import Path

        import db_client
        from tests.auth_support import session_client

        load_id = 9007199254740993
        document_ids = (9007199254740992, 9007199254740993)
        root = Path(settings["_root"])
        root.mkdir(parents=True, exist_ok=True)
        db_client.execute(
            "insert into loads (id, status, booking_number) values (:id, 'New', 'SYNTHETIC-BIGINT-DOC')",
            {"id": load_id},
        )
        try:
            for document_id in document_ids:
                key = f"doc_{document_id}.pdf"
                content = str(document_id).encode()
                (root / key).write_bytes(content)
                db_client.execute(
                    "insert into documents (id, load_id, document_type, filename, file_path, source, status, checksum) "
                    "values (:id, :load, 'load_pdf', :key, :key, 'web', 'available', :checksum)",
                    {"id": document_id, "load": load_id, "key": key, "checksum": hashlib.sha256(content).hexdigest()},
                )
            client = session_client(accounts)
            assert client.get(f"/api/v1/loads/{load_id}/detail").json()["id"] == str(load_id)
            endpoint = f"/api/v1/loads/{load_id}/documents"
            listing = client.get(endpoint)
            assert listing.status_code == 200
            assert {row["id"] for row in listing.json()} == {str(id_) for id_ in document_ids}
            for document_id in document_ids:
                response = client.get(f"{endpoint}/{document_id}/content")
                assert response.status_code == 200
                assert response.content == str(document_id).encode()
                assert client.get(f"/api/v1/loads/{OTHER_LOAD_ID}/documents/{document_id}/content").status_code == 404
        finally:
            db_client.execute("delete from documents where load_id = :id", {"id": load_id})
            db_client.execute("delete from loads where id = :id", {"id": load_id})
