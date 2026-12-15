"""A fresh, evaluator-owned disposable database for EI-EVAL-01B.

The evaluator never writes to the acknowledged scratch database and never
infers row ownership. Instead:

1. The acknowledged URL must pass the certification harness's unchanged gate
   (``require_scratch_database_url``) and carry no connection parameter
   that could route elsewhere (only db_client's QA allow-list of query
   parameters is accepted). Both connection URLs are rebuilt from that
   sanitized configuration; the acknowledged one is used only as an
   administrative connection and must report it is connected there.
2. A new database with a random, never-reused name
   (``calitrans_ineval_disposable_<token>``, carrying the disposable marker) is created
   from ``template0``. Cleanup responsibility starts the moment CREATE
   DATABASE succeeds (the name did not exist, so this run made it): its oid
   is recorded and it is labelled with the token. An existing database of
   that name is refused; nothing is ever reused.
3. The new database must report ``current_database()`` equal to the
   generated name, be on the same server instance as the acknowledged one
   (postmaster start time, port, version and, where readable, the system
   identifier) and be empty before anything is written.
4. On exit, after success or failure, the database is dropped whole when it
   is still the one this run created (same oid, and no label other than this
   run's token); its absence is verified. Nothing else is ever dropped.
"""
from __future__ import annotations

import secrets
from contextlib import contextmanager

LABEL_PREFIX = "calitrans-inbox-eval:"
NAME_PREFIX = "calitrans_ineval_disposable_"


class EvaluationTargetError(RuntimeError):
    """The evaluation target is not a fresh, evaluator-owned database."""


def _instance(conn) -> dict:
    from sqlalchemy import text

    identity = dict(conn.execute(text(
        "select pg_postmaster_start_time()::text as started, inet_server_port() as port, "
        "current_setting('server_version_num') as version")).mappings().one())
    try:
        identity["system_identifier"] = str(conn.execute(
            text("select system_identifier from pg_control_system()")).scalar())
    except Exception:  # not readable for this role: rely on the other fields
        conn.rollback()
        identity["system_identifier"] = None
    return identity


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def sanitized_connection(acknowledged_url: str):
    """The acknowledged URL's connection configuration, explicitly validated:
    a PostgreSQL driver, explicit single host and port, a database name, and
    only query parameters on db_client's QA allow-list. Anything that could
    route a connection elsewhere (dbname, host, hostaddr, port, service,
    options, ...) is refused, never merged."""
    from sqlalchemy.engine import URL, make_url

    from db_client import _QA_ALLOWED_QUERY_PARAMS

    url = make_url(acknowledged_url)
    if url.get_backend_name() != "postgresql":
        raise EvaluationTargetError("the acknowledged URL is not a PostgreSQL URL")
    if not url.host or url.port is None or not url.database:
        raise EvaluationTargetError("the acknowledged URL must give host, port and database explicitly")
    if any(c in url.host for c in ",/") or "," in url.database:
        raise EvaluationTargetError("the acknowledged URL must name a single TCP host and database")
    unsupported = sorted(set(url.query) - _QA_ALLOWED_QUERY_PARAMS)
    if unsupported:
        raise EvaluationTargetError("the acknowledged URL carries unsupported connection parameters: "
                                    + ", ".join(unsupported))
    if any(not isinstance(value, str) for value in url.query.values()):
        raise EvaluationTargetError("the acknowledged URL repeats a connection parameter")
    return URL.create(url.drivername, username=url.username, password=url.password, host=url.host,
                      port=url.port, database=url.database, query=dict(url.query))


def require_current_database(conn, expected: str) -> None:
    from sqlalchemy import text

    actual = conn.execute(text("select current_database()")).scalar()
    if actual != expected:
        raise EvaluationTargetError("connected to a different database than the one validated; nothing was written")


@contextmanager
def evaluator_database(acknowledged_url: str, *, token: str | None = None):
    """Yield ``(url, audit)`` for a freshly created database; drop it on exit."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    from tests.integration.operations_inbox.harness import require_scratch_database_url

    acknowledged = sanitized_connection(require_scratch_database_url(acknowledged_url))
    token = token or secrets.token_hex(6)
    if not token.isalnum() or len(token) > 24:
        raise EvaluationTargetError("invalid evaluator database token")
    name = NAME_PREFIX + token.lower()
    label = LABEL_PREFIX + token
    target = acknowledged.set(database=name)
    admin = create_engine(acknowledged, poolclass=NullPool, isolation_level="AUTOCOMMIT", future=True)
    created = False
    created_oid = None
    audit = {"created": False, "dropped": False, "absent_after_drop": False}
    try:
        with admin.connect() as conn:
            require_current_database(conn, acknowledged.database)
            server = _instance(conn)
            if conn.execute(text("select count(*) from pg_database where datname = :n"), {"n": name}).scalar():
                raise EvaluationTargetError("an evaluation database with this name already exists; "
                                            "evaluation targets are never reused. Nothing was written.")
            try:
                conn.execute(text(f"create database {_quote(name)} template template0"))
            except Exception as exc:
                raise EvaluationTargetError(
                    "could not create an evaluator-owned database (the acknowledged role needs CREATEDB); "
                    "nothing was written") from exc
            # CREATE DATABASE succeeded on a name that did not exist: this run owns it from here on.
            created = audit["created"] = True
            created_oid = conn.execute(text("select oid from pg_database where datname = :n"), {"n": name}).scalar()
            conn.execute(text(f"comment on database {_quote(name)} is :label"), {"label": label})
        fresh = create_engine(target, poolclass=NullPool, future=True)
        try:
            with fresh.connect() as conn:
                require_current_database(conn, name)
                if _instance(conn) != server:
                    raise EvaluationTargetError("the evaluator database is not on the acknowledged server instance")
                tables = conn.execute(text(
                    "select count(*) from information_schema.tables "
                    "where table_schema not in ('pg_catalog', 'information_schema')")).scalar()
                if tables:
                    raise EvaluationTargetError("the newly created evaluator database is not empty")
        finally:
            fresh.dispose()
        yield target.render_as_string(hide_password=False), audit
    finally:
        if created:
            with admin.connect() as conn:
                row = conn.execute(text(
                    "select oid, shobj_description(oid, 'pg_database') from pg_database where datname = :n"),
                    {"n": name}).first()
                ours = (row is not None and (created_oid is None or row[0] == created_oid)
                        and row[1] in (None, label))
                if ours:
                    conn.execute(text(f"drop database {_quote(name)} with (force)"))
                    audit["dropped"] = True
                audit["absent_after_drop"] = not conn.execute(
                    text("select count(*) from pg_database where datname = :n"), {"n": name}).scalar()
        admin.dispose()


_QA_ALLOW = "CALITRANS_ALLOW_QA_DATA"
_QA_IDENTITY = "CALITRANS_QA_DATABASE_IDENTITY"


@contextmanager
def qa_guard_identity(acknowledged_url: str, evaluator_url: str):
    """Keep db_client's QA guard active for the evaluator's database.

    When the operator enabled that guard (CALITRANS_ALLOW_QA_DATA) for the
    acknowledged database, the guard admits exactly one identity. While the
    pipeline runs against the evaluator's own database on the same, verified
    server, that one identity is moved to the evaluator's database and
    restored afterwards; all other guard checks (loopback host, explicit
    port, name marker, routing variables and parameters) still apply. An
    identity naming any other database is refused, never rewritten."""
    import os

    from db_client import database_identity

    if not os.environ.get(_QA_ALLOW) or _QA_IDENTITY not in os.environ:
        yield
        return
    current = os.environ[_QA_IDENTITY]
    if current.strip() != database_identity(acknowledged_url):
        raise EvaluationTargetError(f"{_QA_IDENTITY} does not name the acknowledged database; nothing was rewritten")
    os.environ[_QA_IDENTITY] = database_identity(evaluator_url)
    try:
        yield
    finally:
        os.environ[_QA_IDENTITY] = current
