"""Offline guard for EI-EVAL-01A.

Outside pytest, the application's configuration can resolve the real
DATABASE_URL and API keys (see conftest.py). The evaluation must never reach
a database, a mailbox or a model provider, so while this guard is active every
socket connection, SQLAlchemy engine connection and psycopg connection raises
OfflineAccessBlocked, and each attempt is counted for the report. The pipeline
already treats a failed load or customer lookup as "lookup unavailable".
"""
from __future__ import annotations

import os
import socket
from contextlib import contextmanager
from unittest import mock


class OfflineAccessBlocked(ConnectionError):
    """Raised for any network or database access during an offline evaluation."""


# Model-provider keys are hidden so no client is configured from the environment.
_HIDDEN_ENV = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")


@contextmanager
def offline(attempts: dict):
    attempts.setdefault("network", 0)
    attempts.setdefault("database", 0)

    def refuse(kind: str):
        def _refuse(*_args, **_kwargs):
            attempts[kind] += 1
            raise OfflineAccessBlocked(f"{kind} access is blocked during offline evaluation")
        return _refuse

    patches = [
        mock.patch.object(socket.socket, "connect", refuse("network")),
        mock.patch.object(socket.socket, "connect_ex", refuse("network")),
        mock.patch.object(socket, "create_connection", refuse("network")),
        mock.patch.object(socket, "getaddrinfo", refuse("network")),
    ]
    try:
        from sqlalchemy.engine import Engine
        patches += [mock.patch.object(Engine, "connect", refuse("database")),
                    mock.patch.object(Engine, "begin", refuse("database"))]
    except ImportError:  # pragma: no cover - sqlalchemy is a project requirement
        pass
    # Every application query resolves its engine here (database.db_client
    # re-exports it). Refusing at this point makes a lookup fail identically
    # whether or not the machine has a DATABASE_URL configured.
    import db_client
    patches.append(mock.patch.object(db_client, "get_engine", refuse("database")))
    for module_name in ("psycopg2", "psycopg"):
        try:
            module = __import__(module_name)
        except ImportError:
            continue
        patches.append(mock.patch.object(module, "connect", refuse("database")))
    saved_env = {key: os.environ.pop(key) for key in _HIDDEN_ENV if key in os.environ}
    for patch in patches:
        patch.start()
    try:
        yield attempts
    finally:
        for patch in reversed(patches):
            patch.stop()
        os.environ.update(saved_env)
