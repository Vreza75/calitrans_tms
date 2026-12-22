"""DOC-FINALIZE-01 (EI-EVID-01 D4): document finalize runs on the host
that holds the staged file, never on the scheduled outbox runner.

Unit tests need no database. The PostgreSQL tests run only against
MIGRATION_TEST_DATABASE_URL (a disposable database, full migrations
applied) with synthetic data, and a temporary DOCUMENT_STORAGE_DIR per
simulated host.
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest

from application.auth.models import Role
from tests.auth_support import human_actor
from services import outbox_processor

MIGRATION_TEST_DATABASE_URL = os.environ.get("MIGRATION_TEST_DATABASE_URL")
DISPATCHER = human_actor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER)


@pytest.fixture(autouse=True)
def _current_accounts(accounts):
    """LC-01B.1: each test actor is a human session whose current account
    is active and holds the same role."""
    accounts.register(DISPATCHER)
    return accounts

SYNTHETIC_LOAD_ID = 990001
PDF_BYTES = b"%PDF-1.4 SYNTHETIC-CALITRANS-QA:: doc-finalize-01\n%%EOF\n"


@pytest.fixture(autouse=True)
def _isolated_document_storage(tmp_path, monkeypatch):
    """Keep every document-storage write (staging, owner identity) out of
    the repository's own storage/ folder."""
    import services.document_storage_service as storage_service

    monkeypatch.setattr(storage_service, "DOCUMENT_STORAGE_DIR", str(tmp_path / "isolated-storage"))


class _FakeUploadedFile:
    def __init__(self, name: str, data: bytes):
        self.name = name
        self._data = data

    def seek(self, pos: int) -> None:
        pass

    def read(self) -> bytes:
        return self._data


# --- unit -------------------------------------------------------------------------

def test_document_finalize_is_host_local():
    assert "document.file.finalize" in outbox_processor.HOST_LOCAL_EVENT_TYPES


def test_scheduled_processing_skips_host_local_events_by_default():
    with mock.patch.object(outbox_processor, "transaction"), mock.patch(
        "repositories.outbox_repo.reclaim_stuck_processing"
    ), mock.patch.object(outbox_processor, "process_one", return_value=None) as process_one:
        outbox_processor.process_pending()
    process_one.assert_called_once_with(exclude_event_types=outbox_processor.HOST_LOCAL_EVENT_TYPES)

    owner = "a" * 32
    with mock.patch.object(outbox_processor, "transaction"), mock.patch(
        "repositories.outbox_repo.reclaim_stuck_processing"
    ), mock.patch.object(outbox_processor, "_this_storage_owner", return_value=owner), mock.patch.object(
        outbox_processor, "process_one", return_value=None
    ) as process_one:
        outbox_processor.process_pending(include_host_local=True)
    # Non-host-local first, then only host-local events owned by this host.
    assert process_one.call_args_list == [
        mock.call(exclude_event_types=outbox_processor.HOST_LOCAL_EVENT_TYPES),
        mock.call(only_event_types=outbox_processor.HOST_LOCAL_EVENT_TYPES, owned_by=owner, local_references_only=False),
    ]

    with mock.patch.object(outbox_processor, "transaction"), mock.patch(
        "repositories.outbox_repo.reclaim_stuck_processing"
    ), mock.patch.object(outbox_processor, "_this_storage_owner", return_value=None), mock.patch.object(
        outbox_processor, "process_one", return_value=None
    ) as process_one:
        outbox_processor.process_pending(include_host_local=True)
    # No valid identity: host-local events are not even attempted.
    process_one.assert_called_once_with(exclude_event_types=outbox_processor.HOST_LOCAL_EVENT_TYPES)


@pytest.mark.parametrize("flag, expected", [([], False), (["--include-host-local-events"], True)])
def test_outbox_cli_passes_the_host_local_flag(monkeypatch, flag, expected):
    import scripts.process_outbox as cli

    monkeypatch.setattr(sys, "argv", ["process_outbox.py", "process", *flag])
    with mock.patch("services.outbox_processor.process_pending", return_value=[]) as process_pending:
        assert cli.main() == 0
    assert process_pending.call_args.kwargs["include_host_local"] is expected


def test_attach_finalizes_on_this_host_only_after_the_commit():
    from application.documents import commands

    order = []

    @contextmanager
    def _transaction():
        yield mock.MagicMock()
        order.append("commit")

    with mock.patch("db_client.transaction", _transaction), mock.patch(
        "services.document_storage_service.stage_upload", return_value=("s", "f", "a.pdf", "c")
    ), mock.patch("repositories.document_repo.insert_pending_document", return_value=42), mock.patch(
        "repositories.outbox_repo.enqueue_outbox_event"
    ), mock.patch.object(commands, "_finalize_on_this_host", side_effect=lambda doc_id: order.append(("finalize", doc_id))):
        assert commands.attach_load_document(actor=DISPATCHER, load_id=1, uploaded_file=object()) == 42
    # LC-01B.1: the first commit is the account pre-check before staging;
    # finalisation still runs only after the write transaction commits.
    assert order == ["commit", "commit", ("finalize", 42)]


def test_finalize_failure_never_fails_the_committed_upload(caplog):
    from application.documents import commands

    with mock.patch(
        "services.outbox_processor.process_event_by_key", side_effect=RuntimeError("secret detail /path/x.pdf")
    ):
        commands._finalize_on_this_host(42)  # must not raise
    assert "document_id=42" in caplog.text
    assert "secret detail" not in caplog.text  # only the exception type is logged


# --- PostgreSQL -------------------------------------------------------------------

@pytest.mark.skipif(not MIGRATION_TEST_DATABASE_URL, reason="set MIGRATION_TEST_DATABASE_URL to a disposable PostgreSQL database")
class _PostgresHosts:
    """Disposable database plus one temporary storage root per simulated host."""

    @pytest.fixture(autouse=True)
    def _database(self, monkeypatch):
        import db_client
        from scripts.run_migrations import run as run_migrations

        url = MIGRATION_TEST_DATABASE_URL
        assert run_migrations(url) == 0
        original = db_client.get_secret
        monkeypatch.setattr(db_client, "get_secret", lambda n, d=None: url if n == "DATABASE_URL" else original(n, d))
        db_client._ENGINE_CACHE.pop(url, None)
        db_client.execute("delete from documents where load_id = :id", {"id": SYNTHETIC_LOAD_ID})
        db_client.execute("delete from outbox_events", {})
        db_client.execute("delete from domain_events where aggregate_type = 'document'", {})
        db_client.execute("delete from loads where id = :id", {"id": SYNTHETIC_LOAD_ID})
        db_client.execute(
            "insert into loads (id, status, booking_number) values (:id, 'New', 'SYNTHETIC-CALITRANS-QA::DOC-01')",
            {"id": SYNTHETIC_LOAD_ID},
        )
        yield
        db_client.execute("delete from documents where load_id = :id", {"id": SYNTHETIC_LOAD_ID})
        db_client.execute("delete from outbox_events", {})
        db_client.execute("delete from domain_events where aggregate_type = 'document'", {})
        db_client.execute("delete from loads where id = :id", {"id": SYNTHETIC_LOAD_ID})
        db_client._ENGINE_CACHE.pop(url, None)

    @staticmethod
    def _use_host(monkeypatch, root: Path) -> None:
        """Point document storage at this simulated host's own disk."""
        import services.document_storage_service as storage

        root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(storage, "DOCUMENT_STORAGE_DIR", str(root))

    @staticmethod
    def _document(document_id: int) -> dict:
        import db_client

        return db_client.read_records(
            "select status, file_path from documents where id = :id", {"id": document_id}
        )[0]

    @staticmethod
    def _event(document_id: int) -> dict:
        import db_client

        return db_client.read_records(
            "select status, attempt_count from outbox_events where idempotency_key = :k",
            {"k": f"document_finalize:{document_id}"},
        )[0]

    @staticmethod
    def _attach_without_finalizing(monkeypatch) -> int:
        """An upload whose immediate finalize did not happen (the app host
        stopped right after the commit)."""
        from application.documents import commands

        with mock.patch.object(commands, "_finalize_on_this_host", lambda document_id: None):
            return commands.attach_load_document(
                actor=DISPATCHER, load_id=SYNTHETIC_LOAD_ID, uploaded_file=_FakeUploadedFile("pod.pdf", PDF_BYTES)
            )



@pytest.mark.skipif(not MIGRATION_TEST_DATABASE_URL, reason="set MIGRATION_TEST_DATABASE_URL to a disposable PostgreSQL database")
class TestHostLocalFinalizeOnPostgres(_PostgresHosts):
    def test_upload_is_available_immediately_on_the_host_that_received_it(self, monkeypatch, tmp_path):
        import db_client
        from application.documents.commands import attach_load_document

        app_host = tmp_path / "app-host"
        self._use_host(monkeypatch, app_host)
        document_id = attach_load_document(
            actor=DISPATCHER, load_id=SYNTHETIC_LOAD_ID, uploaded_file=_FakeUploadedFile("pod.pdf", PDF_BYTES)
        )

        document = self._document(document_id)
        assert document["status"] == "available"
        assert (app_host / document["file_path"]).read_bytes() == PDF_BYTES
        assert not list((app_host / ".staging").glob("*"))
        assert self._event(document_id) == {"status": "delivered", "attempt_count": 0}
        published = db_client.read_records(
            "select event_type from domain_events where aggregate_type = 'document' and aggregate_id = :id",
            {"id": str(document_id)},
        )
        assert [e["event_type"] for e in published] == ["document.available"]

    def test_scheduled_runner_never_touches_a_document_staged_on_another_host(self, monkeypatch, tmp_path):
        """The D4 regression: the runner's disk does not have the staged
        file. Before this fix it retried and finally marked the document
        'failed'; now it leaves it for its own host, however many runs."""
        self._use_host(monkeypatch, tmp_path / "app-host")
        document_id = self._attach_without_finalizing(monkeypatch)

        self._use_host(monkeypatch, tmp_path / "runner")
        for _ in range(outbox_processor.MAX_ATTEMPTS + 1):
            assert outbox_processor.process_pending() == []
        assert self._document(document_id)["status"] == "pending"
        assert self._event(document_id) == {"status": "pending", "attempt_count": 0}

    def test_the_app_host_recovers_a_finalize_that_did_not_happen(self, monkeypatch, tmp_path):
        app_host = tmp_path / "app-host"
        self._use_host(monkeypatch, app_host)
        first = self._attach_without_finalizing(monkeypatch)

        from application.documents.commands import attach_load_document

        second = attach_load_document(
            actor=DISPATCHER, load_id=SYNTHETIC_LOAD_ID, uploaded_file=_FakeUploadedFile("bol.pdf", PDF_BYTES)
        )
        for document_id in (first, second):
            assert self._document(document_id)["status"] == "available"
            assert (app_host / self._document(document_id)["file_path"]).exists()

    def test_runner_still_processes_other_events_around_a_pending_document(self, monkeypatch, tmp_path):
        import db_client

        self._use_host(monkeypatch, tmp_path / "app-host")
        document_id = self._attach_without_finalizing(monkeypatch)
        db_client.execute(
            "insert into outbox_events (event_type, aggregate_type, aggregate_id, payload, idempotency_key) "
            "values ('test.other', 'test', '1', cast('{}' as jsonb), 'doc-finalize-01:other')",
            {},
        )
        monkeypatch.setitem(outbox_processor._EVENT_HANDLERS, "test.other", lambda payload: (True, None, ""))

        self._use_host(monkeypatch, tmp_path / "runner")
        results = outbox_processor.process_pending()
        assert [(r["event_type"], r["outcome"]) for r in results] == [("test.other", "delivered")]
        assert self._event(document_id)["status"] == "pending"

    def test_a_claimed_event_is_not_processed_twice_by_key(self, monkeypatch, tmp_path):
        self._use_host(monkeypatch, tmp_path / "app-host")
        document_id = self._attach_without_finalizing(monkeypatch)

        first = outbox_processor.process_event_by_key(f"document_finalize:{document_id}")
        assert first["outcome"] == "delivered"
        assert outbox_processor.process_event_by_key(f"document_finalize:{document_id}") is None
        assert self._event(document_id) == {"status": "delivered", "attempt_count": 0}


# --- DOC-FINALIZE-01-P2: storage ownership and stale-claim fencing ------------------

def _fail_finalize(payload):
    return False, None, "simulated stale failure"


@pytest.mark.skipif(not MIGRATION_TEST_DATABASE_URL, reason="set MIGRATION_TEST_DATABASE_URL to a disposable PostgreSQL database")
class TestOwnershipAndFencingOnPostgres(_PostgresHosts):
    """Two storage roots (host A, host B) sharing one disposable database."""

    def _attempts_and_status(self, document_id: int) -> tuple:
        event = self._event(document_id)
        return event["status"], event["attempt_count"], self._document(document_id)["status"]

    # P2-01 ---------------------------------------------------------------------

    def test_host_b_cannot_consume_attempts_of_a_document_staged_on_host_a(self, monkeypatch, tmp_path):
        self._use_host(monkeypatch, tmp_path / "host-a")
        document_id = self._attach_without_finalizing(monkeypatch)

        self._use_host(monkeypatch, tmp_path / "host-b")
        for _ in range(outbox_processor.MAX_ATTEMPTS + 1):
            outbox_processor.process_host_local_pending()  # recovery path
            outbox_processor.process_pending(include_host_local=True)  # manual operator path
            outbox_processor.process_event_by_key(f"document_finalize:{document_id}")  # by-key path
            import db_client

            db_client.execute("update outbox_events set available_at = now()", {})
        assert self._attempts_and_status(document_id) == ("pending", 0, "pending")

        self._use_host(monkeypatch, tmp_path / "host-a")
        outbox_processor.process_host_local_pending()
        assert self._attempts_and_status(document_id) == ("delivered", 0, "available")

    def test_event_without_an_owner_is_never_claimed_by_any_host(self, monkeypatch, tmp_path):
        import db_client

        self._use_host(monkeypatch, tmp_path / "host-a")
        document_id = self._attach_without_finalizing(monkeypatch)
        db_client.execute(  # an event enqueued before ownership existed
            "update outbox_events set payload = payload - 'storage_owner' where idempotency_key = :k",
            {"k": f"document_finalize:{document_id}"},
        )
        for host in ("host-a", "host-b"):
            self._use_host(monkeypatch, tmp_path / host)
            outbox_processor.process_host_local_pending()
            outbox_processor.process_pending(include_host_local=True)
            assert outbox_processor.process_event_by_key(f"document_finalize:{document_id}") is None
        assert self._attempts_and_status(document_id) == ("pending", 0, "pending")

    def test_unreadable_owner_identity_fails_closed_before_any_write(self, monkeypatch, tmp_path):
        import db_client
        from application.documents.commands import attach_load_document
        from application.exceptions import CommandFailedError

        host = tmp_path / "host-a"
        self._use_host(monkeypatch, host)
        (host / ".storage_owner").write_text("not-a-valid-owner")
        with pytest.raises(CommandFailedError):
            attach_load_document(
                actor=DISPATCHER, load_id=SYNTHETIC_LOAD_ID, uploaded_file=_FakeUploadedFile("pod.pdf", PDF_BYTES)
            )
        assert db_client.read_records("select count(*) as n from documents where load_id = :id", {"id": SYNTHETIC_LOAD_ID})[0]["n"] == 0
        assert not (host / ".staging").exists() or not list((host / ".staging").glob("*"))
        assert outbox_processor.process_host_local_pending() == []  # nothing claimable without an identity

    def test_storage_owner_identity_is_stable_per_root_and_distinct_across_roots(self, monkeypatch, tmp_path):
        from services.document_storage_service import storage_owner_id

        self._use_host(monkeypatch, tmp_path / "host-a")
        owner_a = storage_owner_id()
        assert owner_a and storage_owner_id() == owner_a
        self._use_host(monkeypatch, tmp_path / "host-b")
        assert storage_owner_id() not in (None, owner_a)

    # P2-02 ---------------------------------------------------------------------

    def test_stale_failure_cannot_revert_an_available_document_or_delivered_event(self, monkeypatch, tmp_path):
        import db_client
        from db_client import transaction
        from repositories import outbox_repo

        self._use_host(monkeypatch, tmp_path / "host-a")
        document_id = self._attach_without_finalizing(monkeypatch)
        key = f"document_finalize:{document_id}"

        from services.document_storage_service import storage_owner_id

        with transaction() as conn:  # attempt 1 claims, then stalls
            stale = outbox_repo.claim_pending_by_key(conn, key, owned_by=storage_owner_id())
        db_client.execute("update outbox_events set claimed_at = now() - interval '1 hour' where idempotency_key = :k", {"k": key})
        with transaction() as conn:
            outbox_repo.reclaim_stuck_processing(conn, older_than=outbox_processor.RECLAIM_STALE_AFTER)
        assert outbox_processor.process_event_by_key(key)["outcome"] == "delivered"  # attempt 2 succeeds

        monkeypatch.setitem(outbox_processor._EVENT_HANDLERS, "document.file.finalize", _fail_finalize)
        late = outbox_processor._process_claimed(stale)  # attempt 1 finally reports failure
        assert late["outcome"] == "superseded"
        assert self._attempts_and_status(document_id) == ("delivered", 0, "available")
        published = db_client.read_records(
            "select event_type from domain_events where aggregate_type = 'document' and aggregate_id = :id order by id",
            {"id": str(document_id)},
        )
        assert [e["event_type"] for e in published] == ["document.available"]

    def test_concurrent_finalization_delivers_exactly_once(self, monkeypatch, tmp_path):
        import threading

        host = tmp_path / "host-a"
        self._use_host(monkeypatch, host)
        document_id = self._attach_without_finalizing(monkeypatch)
        key = f"document_finalize:{document_id}"
        barrier, results = threading.Barrier(4), []

        def finalize():
            barrier.wait()
            results.append(outbox_processor.process_event_by_key(key))

        threads = [threading.Thread(target=finalize) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        outcomes = sorted(r["outcome"] for r in results if r is not None)
        assert outcomes == ["delivered"]
        assert self._attempts_and_status(document_id) == ("delivered", 0, "available")
        assert (host / self._document(document_id)["file_path"]).read_bytes() == PDF_BYTES

    def test_unrelated_outbox_events_still_process_and_are_fenced(self, monkeypatch, tmp_path):
        import db_client
        from db_client import transaction
        from repositories import outbox_repo

        db_client.execute(
            "insert into outbox_events (event_type, aggregate_type, aggregate_id, payload, idempotency_key) "
            "values ('test.other', 'test', '1', cast('{}' as jsonb), 'p2:other')",
            {},
        )
        with transaction() as conn:
            stale = outbox_repo.claim_next_pending(conn)
        db_client.execute("update outbox_events set claimed_at = now() - interval '1 hour' where idempotency_key = 'p2:other'", {})
        monkeypatch.setitem(outbox_processor._EVENT_HANDLERS, "test.other", lambda payload: (True, "ok", ""))
        assert [r["outcome"] for r in outbox_processor.process_pending()] == ["delivered"]

        monkeypatch.setitem(outbox_processor._EVENT_HANDLERS, "test.other", lambda payload: (False, None, "late"))
        assert outbox_processor._process_claimed(stale)["outcome"] == "superseded"
        row = db_client.read_records("select status, last_error from outbox_events where idempotency_key = 'p2:other'")[0]
        assert (row["status"], row["last_error"]) == ("delivered", None)


# --- DOC-FINALIZE-01 rename race: another attempt moves the staged file first ------

@contextmanager
def _lost_rename_race(winner: str):
    """An overlapping attempt acts on the same staged file (once), right
    after this attempt's first check of the destination found nothing:
    it 'moves' the staged bytes to the destination (the real winner),
    'replaces' them with a different destination file, or 'removes' the
    staged file without storing anything. (Before ATTACH-DURABILITY-01
    this window sat just before Path.rename; finalize now stores through
    services.object_storage, so the window is after the first get.)"""
    import services.document_storage_service as storage
    from services.object_storage import LocalObjectStore

    original_get = LocalObjectStore.get
    state = {"fired": False}

    def racing_get(self, key):
        result = original_get(self, key)
        if not state["fired"]:
            state["fired"] = True
            root = Path(storage.DOCUMENT_STORAGE_DIR)
            staged = next((root / ".staging").glob("*.staging"))
            if winner == "moves":
                (root / key).write_bytes(staged.read_bytes())
            elif winner == "replaces":
                (root / key).write_bytes(b"different content")
            staged.unlink()
        return result

    with mock.patch.object(LocalObjectStore, "get", racing_get):
        yield


def _staged():
    from services.document_storage_service import stage_upload

    staging_path, final_key, _, checksum = stage_upload(_FakeUploadedFile("pod.pdf", PDF_BYTES), load_id=1)
    return {"staging_relative_path": staging_path, "final_storage_key": final_key, "expected_checksum": checksum}


def _final_path(staged) -> Path:
    import services.document_storage_service as storage

    return Path(storage.DOCUMENT_STORAGE_DIR) / staged["final_storage_key"]


def test_lost_rename_race_with_matching_destination_is_success():
    from services.document_storage_service import finalize

    staged = _staged()
    with _lost_rename_race("moves"):
        assert finalize(**staged) == (True, "")
    assert _final_path(staged).read_bytes() == PDF_BYTES


def test_lost_rename_race_with_different_destination_fails_without_touching_it():
    from services.document_storage_service import finalize

    staged = _staged()
    with _lost_rename_race("replaces"):
        success, error = finalize(**staged)
    assert success is False and "different checksum" in error
    assert _final_path(staged).read_bytes() == b"different content"  # never overwritten


def test_lost_rename_race_with_no_staging_and_no_destination_fails_in_a_controlled_way():
    from services.document_storage_service import finalize

    staged = _staged()
    with _lost_rename_race("removes"):
        success, error = finalize(**staged)  # no exception escapes
    assert success is False and "Staged file not found" in error
    assert not _final_path(staged).exists()


def test_truly_concurrent_finalize_of_one_staged_file_never_reports_failure():
    import threading

    from services.document_storage_service import finalize

    for _ in range(50):
        staged = _staged()
        barrier, results = threading.Barrier(2), []

        def attempt():
            barrier.wait()
            results.append(finalize(**staged))

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert results == [(True, ""), (True, "")]
        assert _final_path(staged).read_bytes() == PDF_BYTES


@pytest.mark.skipif(not MIGRATION_TEST_DATABASE_URL, reason="set MIGRATION_TEST_DATABASE_URL to a disposable PostgreSQL database")
class TestRenameRaceOnPostgres(_PostgresHosts):
    def test_lost_race_at_the_retry_limit_does_not_mark_a_finalized_document_failed(self, monkeypatch, tmp_path):
        """The review's scenario: the current claim, on its last allowed
        attempt, loses the rename to an overlapping attempt that already
        put the correct bytes in place. It must record success."""
        import db_client

        host = tmp_path / "host-a"
        self._use_host(monkeypatch, host)
        document_id = self._attach_without_finalizing(monkeypatch)
        db_client.execute(
            "update outbox_events set attempt_count = :n where idempotency_key = :k",
            {"n": outbox_processor.MAX_ATTEMPTS - 1, "k": f"document_finalize:{document_id}"},
        )

        with _lost_rename_race("moves"):
            result = outbox_processor.process_event_by_key(f"document_finalize:{document_id}")

        assert result["outcome"] == "delivered"
        event, document = self._event(document_id), self._document(document_id)
        assert (event["status"], document["status"]) == ("delivered", "available")
        assert (host / document["file_path"]).read_bytes() == PDF_BYTES
