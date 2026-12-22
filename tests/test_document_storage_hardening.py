"""ATTACH-DURABILITY-01 review remediation: credential containment,
filesystem containment, ambiguous-upload recovery and a cumulative
deadline for synchronous finalization.

No network beyond 127.0.0.1 and no live bucket. Supabase Storage is the
deterministic in-process simulation from test_document_storage_durability
(plus two real local HTTP servers for redirects). PostgreSQL tests run
only against MIGRATION_TEST_DATABASE_URL (a disposable database).
"""
from __future__ import annotations

import hashlib
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import pytest
import requests

from services import object_storage
from services.object_storage import StorageError, SupabaseObjectStore
from tests.test_document_storage_durability import (  # noqa: F401 - fixtures
    BUCKET,
    PDF,
    SECRET,
    SYNTHETIC_LOAD_ID,
    FakeSupabaseStorage,
    TestDurableDocumentsOnPostgres,
    _current_accounts,
    _key,
    _stage,
    _staged_file,
    _store,
    fake_supabase,
    settings,
    supabase_backend,
)

POSIX_ONLY = pytest.mark.skipif(not hasattr(os, "symlink") or os.name != "posix", reason="POSIX symlink semantics")


# --- P2-01 credential containment ---------------------------------------------------

class _Recorder(BaseHTTPRequestHandler):
    """Server B: records every request it receives (it must receive none)."""

    seen: list[dict] = []

    def _record(self):
        type(self).seen.append({"method": self.command, "path": self.path, "headers": dict(self.headers)})
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    do_GET = do_POST = _record

    def log_message(self, *args):
        pass


def _redirector(target: str):
    class _Redirect(BaseHTTPRequestHandler):
        """Server A (the configured storage origin): redirects everything to B."""

        def _redirect(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self.send_response(307 if self.command == "POST" else 302)
            self.send_header("Location", f"{target}{self.path}")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST = _redirect

        def log_message(self, *args):
            pass

    return _Redirect


@pytest.fixture
def two_servers():
    _Recorder.seen = []
    other = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    other_url = f"http://127.0.0.1:{other.server_address[1]}"
    storage = ThreadingHTTPServer(("127.0.0.1", 0), _redirector(other_url))
    for server in (other, storage):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{storage.server_address[1]}", _Recorder.seen
    for server in (other, storage):
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("operation", ["get", "put"])
def test_redirect_is_refused_and_no_credential_reaches_another_origin(two_servers, operation):
    storage_url, seen_by_other = two_servers
    store = SupabaseObjectStore(base_url=storage_url, bucket=BUCKET, secret_key=SECRET, sleep=lambda s: None)
    with pytest.raises(StorageError) as raised:
        if operation == "get":
            store.get("documents/a.pdf")
        else:
            store.put_if_absent("documents/a.pdf", PDF)
    assert seen_by_other == []  # nothing - and so no apikey or bearer - was forwarded
    assert SECRET not in str(raised.value)


def test_every_storage_request_disables_redirects(fake_supabase):
    original = fake_supabase.request
    seen = []

    def spy(method, url, **kwargs):
        seen.append(kwargs.get("allow_redirects"))
        return original(method, url, **kwargs)

    fake_supabase.request = spy
    store = _store(fake_supabase)
    store.put_if_absent("documents/a.pdf", PDF)
    store.get("documents/a.pdf")
    assert seen == [False, False]


@pytest.mark.parametrize("url", [
    "https://",
    "https:///storage",
    "https://user:password@abc.supabase.co",
    "https://abc.supabase.co/rest/v1",
    "https://abc.supabase.co?x=1",
    "https://abc.supabase.co#fragment",
    "http://abc.supabase.co",
    "ftp://abc.supabase.co",
    "https://exa mple.com",
    "https://-bad-.supabase.co",
    "https://abc.supabase.co:99999",
    "abc.supabase.co",
])
def test_malformed_or_unexpected_storage_urls_are_refused(settings, url):
    settings.update(
        DOCUMENT_STORAGE_BACKEND="supabase", DOCUMENT_STORAGE_BUCKET=BUCKET,
        SUPABASE_URL=url, SUPABASE_STORAGE_SECRET_KEY=SECRET,
    )
    with pytest.raises(object_storage.StorageNotConfigured):
        object_storage.supabase_store()


@pytest.mark.parametrize("url, origin", [
    ("https://abc.supabase.co", "https://abc.supabase.co"),
    ("https://abc.supabase.co/", "https://abc.supabase.co"),
    ("https://ABC.Supabase.co:443", "https://abc.supabase.co:443"),
])
def test_valid_storage_origin_is_accepted(settings, url, origin):
    settings.update(
        DOCUMENT_STORAGE_BACKEND="supabase", DOCUMENT_STORAGE_BUCKET=BUCKET,
        SUPABASE_URL=url, SUPABASE_STORAGE_SECRET_KEY=SECRET,
    )
    assert object_storage.supabase_store().base_url == origin


# --- P2-02 filesystem containment ----------------------------------------------------

@POSIX_ONLY
def test_symlinked_staging_file_cannot_publish_outside_bytes(supabase_backend, settings, tmp_path):
    from services.document_storage_service import finalize

    secret = tmp_path / "outside-secret.txt"
    secret.write_bytes(b"outside the storage root")
    staged = _stage()
    staging = _staged_file(settings, staged)
    staging.unlink()
    staging.symlink_to(secret)
    staged["expected_checksum"] = hashlib.sha256(b"outside the storage root").hexdigest()

    success, _ = finalize(**staged)
    assert success is False
    assert b"outside the storage root" not in supabase_backend.objects.values()


@POSIX_ONLY
def test_symlinked_staging_folder_cannot_publish_outside_bytes(supabase_backend, settings, tmp_path):
    from services.document_storage_service import finalize

    staged = _stage()
    root = Path(settings["_root"])
    outside = tmp_path / "outside-dir"
    outside.mkdir()
    name = Path(staged["staging_relative_path"]).name
    (outside / name).write_bytes(b"outside the storage root")
    for leftover in (root / ".staging").iterdir():
        leftover.unlink()
    (root / ".staging").rmdir()
    (root / ".staging").symlink_to(outside, target_is_directory=True)
    staged["expected_checksum"] = hashlib.sha256(b"outside the storage root").hexdigest()

    success, _ = finalize(**staged)
    assert success is False
    assert b"outside the storage root" not in supabase_backend.objects.values()


@POSIX_ONLY
def test_hard_linked_staging_file_is_refused(supabase_backend, settings, tmp_path):
    from services.document_storage_service import finalize

    staged = _stage()
    os.link(_staged_file(settings, staged), tmp_path / "second-name")
    assert finalize(**staged)[0] is False
    assert supabase_backend.objects == {}


@POSIX_ONLY
def test_staging_swapped_for_a_symlink_between_checks_and_read_is_refused(supabase_backend, settings, tmp_path):
    """Replace the staged file with a symlink at the last moment - just
    before the bytes are read - and nothing outside may be published."""
    from services import document_storage_service as storage

    secret = tmp_path / "outside-secret.txt"
    secret.write_bytes(b"outside the storage root")
    staged = _stage()
    staging = _staged_file(settings, staged)
    staged["expected_checksum"] = hashlib.sha256(b"outside the storage root").hexdigest()
    original_get = FakeSupabaseStorage.request

    def swap_then_request(self, method, url, **kwargs):
        if method == "GET" and staging.exists() and not staging.is_symlink():
            staging.unlink()
            staging.symlink_to(secret)
        return original_get(self, method, url, **kwargs)

    with mock.patch.object(FakeSupabaseStorage, "request", swap_then_request):
        assert storage.finalize(**staged)[0] is False
    assert b"outside the storage root" not in supabase_backend.objects.values()


@POSIX_ONLY
def test_local_document_symlinked_outside_the_root_is_not_served(settings, tmp_path):
    secret = tmp_path / "outside-secret.txt"
    secret.write_bytes(b"outside the storage root")
    root = Path(settings["_root"])
    root.mkdir(parents=True)
    (root / "load_1_abc_pod.pdf").symlink_to(secret)
    with pytest.raises(StorageError):
        from services.document_storage_service import read_document_bytes

        read_document_bytes("load_1_abc_pod.pdf", expected_checksum=None)


def test_legitimate_local_storage_still_round_trips(settings):
    from services.document_storage_service import finalize, read_document_bytes

    staged = _stage()
    assert finalize(**staged) == (True, "")
    assert read_document_bytes(staged["final_storage_key"], expected_checksum=staged["expected_checksum"]) == PDF


# --- P2-03 ambiguous upload ----------------------------------------------------------

def test_upload_that_stores_bytes_but_loses_every_response_is_verified_by_readback(supabase_backend, settings):
    from services.document_storage_service import finalize

    staged = _stage()
    supabase_backend.faults = [None, "lost_response", "lost_response", "lost_response"]  # existence check, 3 uploads
    assert finalize(**staged) == (True, "")
    assert supabase_backend.objects[_key(staged)] == PDF
    assert not _staged_file(settings, staged).exists()


def test_ambiguous_upload_with_a_different_stored_object_is_refused_untouched(supabase_backend, settings):
    from services.document_storage_service import finalize

    staged = _stage()
    original = FakeSupabaseStorage._serve

    def store_different_bytes(self, method, url, headers, data):
        return original(self, method, url, headers, b"different bytes" if method == "POST" else data)

    supabase_backend.faults = [None, "lost_response", "lost_response", "lost_response"]
    with mock.patch.object(FakeSupabaseStorage, "_serve", store_different_bytes):
        success, error = finalize(**staged)
    assert success is False and "different checksum" in error
    assert supabase_backend.objects[_key(staged)] == b"different bytes"
    assert _staged_file(settings, staged).exists()


def test_ambiguous_upload_that_cannot_be_verified_stays_retryable(supabase_backend, settings):
    from services.document_storage_service import finalize

    staged = _stage()
    supabase_backend.faults = [None, "connect", "connect", "connect"] + ["connect"] * 3  # uploads and readback fail
    success, error = finalize(**staged)
    assert success is False and "unavailable" in error
    assert _staged_file(settings, staged).exists()  # nothing lost; a later attempt can finish


# --- P2-04 cumulative deadline ---------------------------------------------------------

class _SlowNetwork:
    """Every request takes its whole read timeout and then times out, on a
    controlled clock; sleeps advance the same clock."""

    def __init__(self):
        self.now = 1000.0
        self.requests = 0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def request(self, method, url, timeout=None, **kwargs):
        self.requests += 1
        self.now += timeout[1] if isinstance(timeout, tuple) else timeout
        raise requests.Timeout("simulated slow network")


@pytest.fixture
def slow_supabase(settings, monkeypatch):
    network = _SlowNetwork()
    settings.update(
        DOCUMENT_STORAGE_BACKEND="supabase", DOCUMENT_STORAGE_BUCKET=BUCKET,
        SUPABASE_URL="https://example.invalid", SUPABASE_STORAGE_SECRET_KEY=SECRET,
    )
    monkeypatch.setattr(
        object_storage,
        "supabase_store",
        lambda: SupabaseObjectStore(
            base_url="https://example.invalid", bucket=BUCKET, secret_key=SECRET, session=network, sleep=network.sleep
        ),
    )
    monkeypatch.setattr(object_storage, "_clock", network.clock, raising=False)
    return network


def test_finalize_on_a_slow_network_stays_within_its_budget(slow_supabase, settings):
    from services.document_storage_service import finalize

    budget = getattr(object_storage, "FINALIZE_BUDGET_SECONDS", 60)
    staged = _stage()
    start = slow_supabase.now
    success, error = finalize(**staged)
    assert success is False
    assert slow_supabase.now - start <= budget
    assert _staged_file(settings, staged).exists()


@pytest.mark.skipif(not os.environ.get("MIGRATION_TEST_DATABASE_URL"), reason="set MIGRATION_TEST_DATABASE_URL to a disposable PostgreSQL database")
class TestRemediationOnPostgres(TestDurableDocumentsOnPostgres):
    # Inherits the disposable-database fixture and helpers; its own tests
    # are not re-run here.
    test_upload_and_read_back_through_the_private_bucket = None
    test_crash_after_remote_upload_before_status_commit_recovers_without_staging = None
    test_retrieval_enforces_document_ownership_and_availability = None
    test_tampered_stored_bytes_are_refused = None
    test_existing_local_documents_stay_readable_after_the_default_changes = None
    test_local_document_missing_on_this_host_is_not_found = None

    @staticmethod
    def _event(document_id: int) -> dict:
        import db_client

        return db_client.read_records(
            "select status, attempt_count from outbox_events where idempotency_key = :k",
            {"k": f"document_finalize:{document_id}"},
        )[0]

    def test_ambiguous_upload_at_the_retry_limit_does_not_fail_an_intact_document(self, supabase_backend, settings):
        import db_client
        from services import outbox_processor

        document_id = self._attach(finalize_now=False)
        db_client.execute(
            "update outbox_events set attempt_count = :n where idempotency_key = :k",
            {"n": outbox_processor.MAX_ATTEMPTS - 1, "k": f"document_finalize:{document_id}"},
        )
        supabase_backend.faults = [None, "lost_response", "lost_response", "lost_response"]
        result = outbox_processor.process_event_by_key(f"document_finalize:{document_id}")
        assert result["outcome"] == "delivered"
        assert self._row(document_id)["status"] == "available"

    def test_synchronous_upload_is_bounded_and_skips_recovery_without_budget(self, slow_supabase, settings):
        """Five older pending uploads plus a new one, on a network where
        every request times out: the upload request must return within its
        budget, must not claim the older events, and must not leave
        anything terminally failed."""
        from application.documents import commands

        older = [self._attach(finalize_now=False) for _ in range(5)]
        budget = getattr(commands, "SYNC_FINALIZE_BUDGET_SECONDS", 20)
        start = slow_supabase.now
        newest = self._attach()
        assert slow_supabase.now - start <= budget
        for document_id in older:
            assert self._event(document_id) == {"status": "pending", "attempt_count": 0}
        newest_event = self._event(newest)
        assert newest_event["status"] == "pending" and newest_event["attempt_count"] <= 1
        assert self._row(newest)["status"] == "pending"


def test_attempt_timeouts_and_backoff_never_exceed_the_remaining_budget(monkeypatch):
    network = _SlowNetwork()
    monkeypatch.setattr(object_storage, "_clock", network.clock)
    seen = []
    original = network.request

    def record(method, url, timeout=None, **kwargs):
        seen.append(timeout)
        return original(method, url, timeout=timeout, **kwargs)

    network.request = record
    store = SupabaseObjectStore(base_url="https://example.invalid", bucket=BUCKET, secret_key=SECRET, session=network, sleep=network.sleep)
    start = network.now
    with object_storage.deadline(5.0):
        with pytest.raises(object_storage.StorageDeadlineExceeded):
            store.get("documents/a.pdf")
    assert network.now - start <= 5.0
    assert all(connect + read <= 5.0 for connect, read in seen)


def test_nested_deadline_keeps_the_earlier_expiry(monkeypatch):
    network = _SlowNetwork()
    monkeypatch.setattr(object_storage, "_clock", network.clock)
    with object_storage.deadline(5.0) as outer:
        with object_storage.deadline(60.0) as inner:
            assert inner is outer
        with object_storage.deadline(2.0) as tighter:
            assert tighter.remaining() == 2.0


def test_verified_existing_object_removes_the_redundant_staged_copy(supabase_backend, settings):
    """P3-01: an earlier attempt stored the object but stopped before
    deleting staging; the next attempt verifies it and cleans up."""
    from services.document_storage_service import finalize

    staged = _stage()
    supabase_backend.objects[_key(staged)] = PDF
    assert _staged_file(settings, staged).exists()
    assert finalize(**staged) == (True, "")
    assert not _staged_file(settings, staged).exists()


def test_deadline_exhaustion_is_a_retryable_failure_that_keeps_staging(slow_supabase, settings):
    from services.document_storage_service import finalize

    staged = _stage()
    with object_storage.deadline(3.0):
        success, error = finalize(**staged)
    assert success is False and "budget" in error
    assert _staged_file(settings, staged).exists()


# --- recovery closure: upload-triggered recovery must not spend older attempts ------

class _SlowForSomeKeys(FakeSupabaseStorage):
    """Storage that works, on a controlled clock: requests for keys in
    `slow_keys` take `delay` seconds, everything else is instant. A request
    whose read timeout is shorter than its delay times out (and stores
    nothing)."""

    def __init__(self, delay: float):
        super().__init__()
        self.now, self.delay, self.slow_keys = 1000.0, delay, set()

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def request(self, method, url, timeout=None, headers=None, data=None, allow_redirects=True):
        if any(url.endswith(key) for key in self.slow_keys):
            if timeout[1] < self.delay:
                self.now += timeout[1]
                raise requests.Timeout("simulated slow storage")
            self.now += self.delay
        return super().request(method, url, timeout=timeout, headers=headers, data=data, allow_redirects=allow_redirects)


@pytest.mark.skipif(not os.environ.get("MIGRATION_TEST_DATABASE_URL"), reason="set MIGRATION_TEST_DATABASE_URL to a disposable PostgreSQL database")
class TestUploadRecoveryOnPostgres(TestRemediationOnPostgres):
    test_ambiguous_upload_at_the_retry_limit_does_not_fail_an_intact_document = None
    test_synchronous_upload_is_bounded_and_skips_recovery_without_budget = None

    @pytest.fixture
    def slow_older_storage(self, settings, monkeypatch):
        network = _SlowForSomeKeys(delay=9.0)
        settings.update(
            DOCUMENT_STORAGE_BACKEND="supabase", DOCUMENT_STORAGE_BUCKET=BUCKET,
            SUPABASE_URL="https://example.invalid", SUPABASE_STORAGE_SECRET_KEY=SECRET,
        )
        monkeypatch.setattr(
            object_storage,
            "supabase_store",
            lambda: SupabaseObjectStore(
                base_url="https://example.invalid", bucket=BUCKET, secret_key=SECRET, session=network, sleep=network.sleep
            ),
        )
        monkeypatch.setattr(object_storage, "_clock", network.clock)
        return network

    def test_repeated_uploads_cannot_exhaust_an_older_documents_attempts(self, slow_older_storage, settings):
        import db_client
        from services import outbox_processor

        older = self._attach(finalize_now=False)
        reference = self._row(older)["file_path"]
        slow_older_storage.slow_keys.add(reference.split("/", 1)[1])

        for _ in range(outbox_processor.MAX_ATTEMPTS + 1):
            newest = self._attach()  # the new upload itself still finalizes at once
            assert self._row(newest)["status"] == "available"
            db_client.execute("update outbox_events set available_at = now() where status = 'pending'", {})

        assert self._event(older) == {"status": "pending", "attempt_count": 0}
        assert self._row(older)["status"] == "pending"

        # Explicit owner-scoped recovery still finishes it, with full timeouts.
        outbox_processor.process_host_local_pending()
        assert self._row(older)["status"] == "available"
        assert self._event(older)["status"] == "delivered"

    def test_local_backend_uploads_still_recover_older_local_documents(self, settings):
        older = self._attach(finalize_now=False)
        assert not self._row(older)["file_path"].startswith("supabase:")
        self._attach()
        assert self._row(older)["status"] == "available"
