"""Negative controls never connect to persistent QA or any real database."""
import pytest

import db_client


def _ack(monkeypatch, identity):
    monkeypatch.setenv("CALITRANS_ALLOW_QA_DATA", "YES_I_UNDERSTAND_QA_DATA_ONLY")
    monkeypatch.setenv("CALITRANS_QA_DATABASE_IDENTITY", identity)
    for name in db_client._QA_UNSAFE_LIBPQ_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_persistent_qa_is_rejected_before_connection(monkeypatch):
    _ack(monkeypatch, "127.0.0.1:5433/calitrans_qa")
    monkeypatch.setenv("CALITRANS_DESTRUCTIVE_TEST_TOKEN", "a" * 32)
    monkeypatch.setattr(db_client, "get_engine", lambda *_: pytest.fail("must not connect"))
    with pytest.raises(RuntimeError, match="persistent operational QA"):
        db_client.require_destructive_test_target("postgresql://x:y@127.0.0.1:5433/calitrans_qa")


def test_inbox_reset_entry_points_reject_persistent_qa(monkeypatch):
    from tests.integration.operations_inbox.harness import reset_scratch_data, reset_scratch_schema
    _ack(monkeypatch, "127.0.0.1:5433/calitrans_qa")
    monkeypatch.setenv("CALITRANS_DESTRUCTIVE_TEST_TOKEN", "a" * 32)
    monkeypatch.setattr(db_client, "get_engine", lambda *_: pytest.fail("must not connect"))
    for operation in (reset_scratch_data, reset_scratch_schema):
        with pytest.raises(RuntimeError, match="persistent operational QA"):
            operation("postgresql://x:y@127.0.0.1:5433/calitrans_qa")


def test_disposable_name_cannot_reuse_persistent_qa_endpoint(monkeypatch):
    token = "a" * 32
    _ack(monkeypatch, f"127.0.0.1:5433/calitrans_disposable_{token}")
    monkeypatch.setenv("CALITRANS_DESTRUCTIVE_TEST_TOKEN", token)
    monkeypatch.setattr(db_client, "get_engine", lambda *_: pytest.fail("must not connect"))
    with pytest.raises(RuntimeError, match="persistent operational QA"):
        db_client.require_destructive_test_target(f"postgresql://x:y@127.0.0.1:5433/calitrans_disposable_{token}")


def test_routing_override_is_rejected_before_connection(monkeypatch):
    token = "a" * 32
    _ack(monkeypatch, f"127.0.0.1:55446/calitrans_disposable_{token}")
    monkeypatch.setenv("CALITRANS_DESTRUCTIVE_TEST_TOKEN", token)
    monkeypatch.setattr(db_client, "get_engine", lambda *_: pytest.fail("must not connect"))
    with pytest.raises(RuntimeError, match="connection parameter"):
        db_client.require_destructive_test_target(f"postgresql://x:y@127.0.0.1:55446/calitrans_disposable_{token}?host=127.0.0.1")


def test_missing_marker_fails_closed(monkeypatch):
    token = "a" * 32
    _ack(monkeypatch, f"127.0.0.1:55446/calitrans_disposable_{token}")
    monkeypatch.setenv("CALITRANS_DESTRUCTIVE_TEST_TOKEN", token)
    def fail(*_):
        raise OSError("synthetic missing marker")
    monkeypatch.setattr(db_client, "get_engine", fail)
    with pytest.raises(RuntimeError, match="marker"):
        db_client.require_destructive_test_target(f"postgresql://x:y@127.0.0.1:55446/calitrans_disposable_{token}")
