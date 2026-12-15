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


def _identity(host, port, database) -> tuple:
    return (str(host or "").lower(), str(port or 5432), str(database or "").lower())


@contextmanager
def database_only(attempts: dict, allowed_url: str):
    """Like ``offline`` (EI-EVAL-01B), but database connections to exactly
    ``allowed_url`` (an acknowledged disposable database) are permitted.
    Every socket stays blocked. Any SQLAlchemy engine, ``db_client.get_engine``
    call or direct psycopg2/psycopg connection for another target is refused
    and counted under ``database``."""
    from sqlalchemy.engine import Engine, make_url

    allowed = make_url(allowed_url)
    allowed_id = _identity(allowed.host, allowed.port, allowed.database)
    attempts.setdefault("network", 0)
    attempts.setdefault("database", 0)
    attempts.setdefault("database_allowed", 0)
    attempts.setdefault("driver_allowed", 0)

    def refuse(kind: str):
        def _refuse(*_args, **_kwargs):
            attempts[kind] += 1
            raise OfflineAccessBlocked(f"{kind} access is blocked during this evaluation")
        return _refuse

    def gate(original, url_of):
        def _gated(*args, **kwargs):
            url = url_of(*args, **kwargs)
            if url is None or _identity(url.host, url.port, url.database) != allowed_id:
                attempts["database"] += 1
                raise OfflineAccessBlocked("database access outside the disposable target is blocked")
            attempts["database_allowed"] += 1
            return original(*args, **kwargs)
        return _gated

    def driver_gate(original):
        # Direct DB-API connections (SQLAlchemy's own included): a DSN string
        # or keyword arguments naming host, port and dbname/database.
        def _gated(*args, **kwargs):
            params = dict(kwargs)
            dsn = args[0] if args else params.pop("dsn", None)
            if dsn:
                try:
                    from psycopg2.extensions import parse_dsn
                    params = {**parse_dsn(dsn), **params}
                except Exception:  # unparseable DSN: refuse below
                    params = {}
            target = _identity(params.get("host"), params.get("port"),
                               params.get("dbname") or params.get("database"))
            if target != allowed_id:
                attempts["database"] += 1
                raise OfflineAccessBlocked("database access outside the disposable target is blocked")
            attempts["driver_allowed"] += 1
            return original(*args, **kwargs)
        return _gated

    import db_client
    patches = [
        mock.patch.object(socket.socket, "connect", refuse("network")),
        mock.patch.object(socket.socket, "connect_ex", refuse("network")),
        mock.patch.object(socket, "create_connection", refuse("network")),
        mock.patch.object(socket, "getaddrinfo", refuse("network")),
        mock.patch.object(Engine, "connect", gate(Engine.connect, lambda engine, *a, **k: engine.url)),
        mock.patch.object(Engine, "begin", gate(Engine.begin, lambda engine, *a, **k: engine.url)),
        mock.patch.object(db_client, "get_engine", gate(
            db_client.get_engine, lambda database_url=None, *a, **k: make_url(database_url) if database_url else None)),
    ]
    for module_name in ("psycopg2", "psycopg"):
        try:
            module = __import__(module_name)
        except ImportError:
            continue
        patches.append(mock.patch.object(module, "connect", driver_gate(module.connect)))
    saved_env = {key: os.environ.pop(key) for key in _HIDDEN_ENV if key in os.environ}
    for patch in patches:
        patch.start()
    try:
        yield attempts
    finally:
        for patch in reversed(patches):
            patch.stop()
        os.environ.update(saved_env)
