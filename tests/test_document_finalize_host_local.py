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

from application.auth.models import AuthenticatedActor, Role
from services import outbox_processor

MIGRATION_TEST_DATABASE_URL = os.environ.get("MIGRATION_TEST_DATABASE_URL")
DISPATCHER = AuthenticatedActor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER)
SYNTHETIC_LOAD_ID = 990001
PDF_BYTES = b"%PDF-1.4 SYNTHETIC-CALITRANS-QA:: doc-finalize-01\n%%EOF\n"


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

    with mock.patch.object(outbox_processor, "transaction"), mock.patch(
        "repositories.outbox_repo.reclaim_stuck_processing"
    ), mock.patch.object(outbox_processor, "process_one", return_value=None) as process_one:
        outbox_processor.process_pending(include_host_local=True)
    process_one.assert_called_once_with(exclude_event_types=())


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
    assert order == ["commit", ("finalize", 42)]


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
class TestHostLocalFinalizeOnPostgres:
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
