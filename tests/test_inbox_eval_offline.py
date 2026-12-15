"""EI-EVAL-01A: the evaluation cannot reach a network, database or model provider."""
import os
import socket

import pytest

from evaluation.inbox_eval.offline import OfflineAccessBlocked, offline


def test_socket_and_database_access_are_blocked_and_counted():
    import db_client
    from sqlalchemy import create_engine

    attempts = {}
    with offline(attempts):
        with pytest.raises(OfflineAccessBlocked):
            socket.create_connection(("example.com", 443))
        with pytest.raises(OfflineAccessBlocked):
            socket.socket().connect(("127.0.0.1", 5432))
        with pytest.raises(OfflineAccessBlocked):
            db_client.get_engine("postgresql://u:p@127.0.0.1:5432/x")
        with pytest.raises(OfflineAccessBlocked):
            create_engine("sqlite://").connect()
    assert attempts == {"network": 2, "database": 2}


def test_application_queries_fail_inside_the_guard():
    from db_client import read_df

    attempts = {}
    with offline(attempts):
        with pytest.raises(OfflineAccessBlocked):
            read_df("select 1")
    assert attempts["database"] == 1


def test_model_provider_keys_are_hidden_and_restored(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    with offline({}):
        assert "OPENAI_API_KEY" not in os.environ
    assert os.environ["OPENAI_API_KEY"] == "sk-test-not-real"


def test_guard_is_removed_afterwards():
    with offline({}):
        pass
    assert socket.socket.connect.__qualname__ != "offline.<locals>.refuse.<locals>._refuse"
