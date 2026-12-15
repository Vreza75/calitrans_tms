"""A fresh, evaluator-owned disposable database for EI-EVAL-01B.

The evaluator never writes to the acknowledged scratch database and never
infers row ownership. Instead:

1. The acknowledged URL must pass the certification harness's unchanged gate
   (``require_scratch_database_url``) and, at this boundary, match the
   acknowledged identity exactly: PostgreSQL database names are
   case-sensitive, whatever the optional QA guard does. It must carry no
   connection parameter that could route elsewhere (only db_client's QA
   allow-list of query parameters is accepted), and no libpq routing
   environment variable (PGHOSTADDR, PGHOST, PGSERVICE, ...) may be set
   before the first connection. Both connection URLs are rebuilt from that
   sanitized configuration.
2. The administrative connection must report the acknowledged server
   address, port and ``current_database()``; it is used only to create and
   drop the evaluator's database.
3. A new database with a random, never-reused name
   (``calitrans_ineval_disposable_<token>``, carrying the disposable marker)
   is created from ``template0``, its oid is recorded, and it is labelled
   with the token. An existing database of that name is refused.
4. The new database must report ``current_database()`` equal to the
   generated name, be on the same server instance and address as the
   acknowledged one (postmaster start time, address, port, version and,
   where readable, the system identifier) and be empty before anything is
   written.
5. On exit, after success or failure, the database is dropped only when its
   recorded oid is known and the database under its name still has that
   oid. Otherwise (oid never recorded, renamed, replaced) every database is
   preserved and cleanup is reported unresolved: added as a note to the
   original failure, or raised as CleanupUnresolvedError when the run
   itself succeeded. Nothing else is ever dropped.
"""
from __future__ import annotations

import os
import secrets
from contextlib import contextmanager

LABEL_PREFIX = "calitrans-inbox-eval:"
NAME_PREFIX = "calitrans_ineval_disposable_"
IDENTITY_ENV_VAR = "INBOX_CERTIFICATION_DATABASE_IDENTITY"
# libpq reads these when a parameter is not given explicitly (PGHOSTADDR even
# when host is given), so they could redirect the administrative connection.
ROUTING_ENV = ("PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGSERVICE", "PGSERVICEFILE", "PGSYSCONFDIR",
               "PGOPTIONS", "PGTARGETSESSIONATTRS", "PGLOADBALANCEHOSTS")


class EvaluationTargetError(RuntimeError):
    """The evaluation target is not a fresh, evaluator-owned database."""


class CleanupUnresolvedError(EvaluationTargetError):
    """The evaluator database could not be proven to be the one this run
    created, so it was preserved for manual review."""


def _instance(conn) -> dict:
    from sqlalchemy import text

    identity = dict(conn.execute(text(
        "select pg_postmaster_start_time()::text as started, host(inet_server_addr()) as address, "
        "inet_server_port() as port, current_setting('server_version_num') as version")).mappings().one())
    try:
        identity["system_identifier"] = str(conn.execute(
            text("select system_identifier from pg_control_system()")).scalar())
    except Exception:  # not readable for this role: rely on the other fields
        conn.rollback()
        identity["system_identifier"] = None
    return identity


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def require_exact_acknowledgement(url) -> None:
    """The acknowledged identity must name this database exactly. Host names
    compare case-insensitively; database names, as in PostgreSQL, do not."""
    expected = os.environ.get(IDENTITY_ENV_VAR, "").strip()
    host_port, _, database = expected.rpartition("/")
    actual_host_port = f"{url.host.lower()}:{url.port}"
    if host_port.lower() != actual_host_port or database != url.database:
        raise EvaluationTargetError(
            f"{IDENTITY_ENV_VAR} does not name this database exactly (database names are case-sensitive); "
            "nothing was written")


def require_no_routing_environment() -> None:
    present = [name for name in ROUTING_ENV if os.environ.get(name)]
    if present:
        raise EvaluationTargetError("libpq routing environment variables are set (" + ", ".join(present)
                                    + "); they can redirect the connection. Nothing was written.")


def expected_addresses(url) -> set:
    """Server addresses the acknowledged host denotes."""
    import ipaddress
    import socket

    try:
        return {ipaddress.ip_address(url.host)}
    except ValueError:
        return {ipaddress.ip_address(info[4][0])
                for info in socket.getaddrinfo(url.host, url.port, type=socket.SOCK_STREAM)}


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


def _cleanup(conn, name: str, created_oid, audit: dict) -> str | None:
    """Drop the evaluator database only when its recorded oid still holds its
    name. Returns why cleanup is unresolved, or None."""
    from sqlalchemy import text

    if created_oid is None:
        return "the created database's oid was never recorded, so ownership cannot be proven"
    holder = conn.execute(text("select oid from pg_database where datname = :n"), {"n": name}).scalar()
    if holder == created_oid:
        conn.execute(text(f"drop database {_quote(name)} with (force)"))
        audit["dropped"] = True
    ours_remaining = conn.execute(text("select datname from pg_database where oid = :o"), {"o": created_oid}).scalar()
    audit["absent_after_drop"] = ours_remaining is None
    if ours_remaining is not None:
        return f"the created database is now named {ours_remaining!r}"
    if holder is not None and holder != created_oid:
        return "a different database now holds the evaluator database's name"
    return None


@contextmanager
def evaluator_database(acknowledged_url: str, *, token: str | None = None):
    """Yield ``(url, audit)`` for a freshly created database; drop it on exit."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    from tests.integration.operations_inbox.harness import require_scratch_database_url

    acknowledged = sanitized_connection(require_scratch_database_url(acknowledged_url))
    require_exact_acknowledgement(acknowledged)
    require_no_routing_environment()
    addresses = expected_addresses(acknowledged)
    token = token or secrets.token_hex(6)
    if not token.isalnum() or len(token) > 24:
        raise EvaluationTargetError("invalid evaluator database token")
    name = NAME_PREFIX + token.lower()
    label = LABEL_PREFIX + token
    target = acknowledged.set(database=name)
    admin = create_engine(acknowledged, poolclass=NullPool, isolation_level="AUTOCOMMIT", future=True)
    created = False
    created_oid = None
    original = None
    audit = {"created": False, "dropped": False, "absent_after_drop": False, "unresolved": None}
    try:
        with admin.connect() as conn:
            require_current_database(conn, acknowledged.database)
            server = _instance(conn)
            import ipaddress
            if (server["address"] is None or ipaddress.ip_address(server["address"]) not in addresses
                    or server["port"] != acknowledged.port):
                raise EvaluationTargetError("the administrative connection reached a different server address or "
                                            "port than acknowledged; nothing was written")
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
    except BaseException as exc:
        original = exc
        raise
    finally:
        problem = None
        if created:
            try:
                with admin.connect() as conn:
                    problem = _cleanup(conn, name, created_oid, audit)
            except Exception as exc:  # keep the original failure; report this one
                problem = f"cleanup failed ({type(exc).__name__})"
        admin.dispose()
        if problem:
            audit["unresolved"] = problem
            message = (f"evaluator database cleanup unresolved for {name}: {problem}. "
                       "Every database was preserved for manual review.")
            if original is not None:
                original.add_note(message)
            else:
                raise CleanupUnresolvedError(message)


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
