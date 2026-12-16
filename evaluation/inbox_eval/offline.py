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
    # Host names are case-insensitive; PostgreSQL database names are not.
    return (str(host or "").lower(), str(port or 5432), str(database or ""))


# Direct-driver connection parameters the gate understands. Anything else
# (hostaddr naming another address, service, servicefile, target_session_attrs,
# load_balance_hosts, passfile, ...) could route the connection elsewhere or
# is unrecognized, so it is refused.
_DRIVER_KEYS = frozenset({
    "host", "hostaddr", "port", "dbname", "database", "user", "password", "connect_timeout",
    "application_name", "sslmode", "client_encoding", "options",
    # Python-side arguments of psycopg2.connect / psycopg.connect, not libpq routing.
    "connection_factory", "cursor_factory", "async", "async_", "autocommit", "row_factory",
    "prepare_threshold", "context",
})
# libpq reads these when a connection parameter is absent (PGHOSTADDR even
# when host is given); they are removed while the guard is active and any
# reappearance refuses the connection.
_ROUTING_ENV = ("PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGSERVICE", "PGSERVICEFILE", "PGSYSCONFDIR")


class _Refused(ValueError):
    pass


def _parse_dsn(dsn: str) -> dict:
    try:
        from psycopg2.extensions import parse_dsn
    except ImportError:  # psycopg 3 only
        from psycopg.conninfo import conninfo_to_dict as parse_dsn
    try:
        return dict(parse_dsn(dsn))
    except Exception:
        raise _Refused("unparseable connection string") from None


def driver_target(args: tuple, kwargs: dict, allowed_host: str) -> tuple:
    """The (host, port, database) a direct driver call would reach, or
    ``_Refused`` when that cannot be established exactly: an unparseable or
    non-string DSN, an unrecognized parameter, a missing host/port/dbname, a
    multi-host list, a hostaddr that is not the allowed host's own address,
    or a routing environment variable."""
    import ipaddress

    params = dict(kwargs)
    dsn = args[0] if args else params.pop("dsn", params.pop("conninfo", None))
    if len(args) > 1:
        raise _Refused("unrecognized positional arguments")
    if dsn is not None and not isinstance(dsn, str):
        raise _Refused("non-string connection string")
    if dsn:
        from_dsn = _parse_dsn(dsn)
        for key in set(from_dsn) & set(params):
            if str(from_dsn[key]) != str(params[key]):
                raise _Refused(f"conflicting {key}")
        params = {**from_dsn, **params}
    unknown = sorted(set(params) - _DRIVER_KEYS)
    if unknown:
        raise _Refused("unrecognized connection parameters: " + ", ".join(unknown))
    present = [key for key in _ROUTING_ENV if os.environ.get(key)]
    if present:
        raise _Refused("routing environment variables are set: " + ", ".join(present))
    if params.get("dbname") and params.get("database") and params["dbname"] != params["database"]:
        raise _Refused("conflicting dbname")
    host, port = params.get("host"), params.get("port")
    database = params.get("dbname") or params.get("database")
    if not host or port in (None, "") or not database:
        raise _Refused("host, port and dbname must all be given explicitly")
    if any("," in str(value) for value in (host, port, params.get("hostaddr") or "")):
        raise _Refused("multi-host connection strings are not supported")
    hostaddr = params.get("hostaddr")
    if hostaddr not in (None, ""):
        try:
            same = ipaddress.ip_address(str(hostaddr)) == ipaddress.ip_address(str(allowed_host))
        except ValueError:
            same = False
        if not same:
            raise _Refused("hostaddr does not match the allowed host")
    return _identity(host, port, database)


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
        # Direct DB-API connections, SQLAlchemy's own included (connect_args
        # and URL query parameters arrive here as keyword arguments).
        def _gated(*args, **kwargs):
            try:
                target = driver_target(args, kwargs, allowed.host)
            except _Refused:
                target = None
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
    saved_env = {key: os.environ.pop(key) for key in (*_HIDDEN_ENV, *_ROUTING_ENV) if key in os.environ}
    for patch in patches:
        patch.start()
    try:
        yield attempts
    finally:
        for patch in reversed(patches):
            patch.stop()
        os.environ.update(saved_env)
