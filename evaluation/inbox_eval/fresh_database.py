"""A fresh, evaluator-owned disposable database for EI-EVAL-01B.

The evaluator never writes to the acknowledged scratch database and never
infers row ownership. Instead:

1. The acknowledged URL must pass the certification harness's unchanged gate
   (``require_scratch_database_url``). It is used only as an administrative
   connection to its server.
2. A new database with a random, never-reused name
   (``calitrans_ineval_disposable_<token>``, carrying the disposable marker) is created
   from ``template0`` and labelled with the token. An existing database of
   that name is refused; nothing is ever reused.
3. The new database must be on the same server instance as the acknowledged
   one (postmaster start time, port, version and, where readable, the
   system identifier) and must be empty before anything is written.
4. On exit the database is dropped whole, after its label is confirmed to
   be this run's token; its absence is verified.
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


@contextmanager
def evaluator_database(acknowledged_url: str, *, token: str | None = None):
    """Yield ``(url, audit)`` for a freshly created database; drop it on exit."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.pool import NullPool

    from tests.integration.operations_inbox.harness import require_scratch_database_url

    acknowledged = make_url(require_scratch_database_url(acknowledged_url))
    token = token or secrets.token_hex(6)
    if not token.isalnum() or len(token) > 24:
        raise EvaluationTargetError("invalid evaluator database token")
    name = NAME_PREFIX + token.lower()
    label = LABEL_PREFIX + token
    admin = create_engine(acknowledged, poolclass=NullPool, isolation_level="AUTOCOMMIT", future=True)
    target = acknowledged.set(database=name)
    created = False
    audit = {"created": False, "dropped": False, "absent_after_drop": False}
    try:
        with admin.connect() as conn:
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
            created = audit["created"] = True
            conn.execute(text(f"comment on database {_quote(name)} is :label"), {"label": label})
        fresh = create_engine(target, poolclass=NullPool, future=True)
        try:
            with fresh.connect() as conn:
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
                owner_label = conn.execute(text(
                    "select shobj_description(oid, 'pg_database') from pg_database where datname = :n"),
                    {"n": name}).scalar()
                if owner_label == label:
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
    if current.strip().lower() != database_identity(acknowledged_url).lower():
        raise EvaluationTargetError(f"{_QA_IDENTITY} does not name the acknowledged database; nothing was rewritten")
    os.environ[_QA_IDENTITY] = database_identity(evaluator_url)
    try:
        yield
    finally:
        os.environ[_QA_IDENTITY] = current
