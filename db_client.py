from __future__ import annotations

import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import OperationalError, ProgrammingError

from application.exceptions import ConflictError
from config import DOCUMENT_STORAGE_DIR, EDITABLE_COLUMNS, get_config_source, get_secret
from utils.error_sanitizer import sanitize_message


SM_TO_DB_COLUMNS = {
    "TYPE": "type",
    "Load ID": "load_id",
    "Date": "load_date",
    "Booking Number": "booking_number",
    "Reference Number": "reference_number",
    "Container Number": "container_number",
    "Customer": "customer",
    "Port": "port",
    "Warehouse": "warehouse",
    "Address": "address",
    "Full Return Terminal": "full_return_terminal",
    "Document Cutoff": "document_cutoff",
    "Delivery Need Date": "delivery_need_date",
    "LFD": "lfd",
    "Status": "status",
    "Driver Name": "driver_name",
    "Truck Assigned": "truck_assigned",
    "Chassis": "chassis",
    "Size": "size",
    "Billing Notes": "billing_notes",
    "Dispatcher Notes": "dispatcher_notes",
    "Ready for ProfitTools": "ready_for_profittools",
    "Rate": "rate",
}

DB_TO_APP_COLUMNS = {value: key for key, value in SM_TO_DB_COLUMNS.items()}

LOAD_INSERT_COLUMNS = list(SM_TO_DB_COLUMNS.values())

# Only the canonical dispatch service supplies this internal capability when
# writing a projection already validated under its transaction locks.
_CANONICAL_DISPATCH_WRITE = object()


def _reject_unguarded_dispatch_write(updates: dict[str, Any]) -> None:
    from application.assignments.flags import owner_operator_features_enabled
    if not owner_operator_features_enabled():
        return
    from application.exceptions import ValidationError
    from services.dispatch_stages import SHARED_STAGES
    if ({"driver_name", "truck_assigned"} & updates.keys()
            or str(updates.get("status") or "").strip().casefold() in {stage.casefold() for stage in SHARED_STAGES}):
        raise ValidationError("Dispatch assignment and operational status require the guarded workflow.")


# Fields the Order Detail Editor is allowed to update.
# This protects system columns like id, created_at, updated_at.
ORDER_EDITOR_EDITABLE_APP_COLUMNS = {
    "TYPE",
    "Load ID",
    "Booking Number",
    "Reference Number",
    "Container Number",
    "Customer",
    "Port",
    "Warehouse",
    "Address",
    "Document Cutoff",
    "Delivery Need Date",
    "LFD",
    "Status",
    "Driver Name",
    "Truck Assigned",
    "Chassis",
    "Size",
    "Dispatcher Notes",
}


def _editable_db_columns() -> set[str]:
    """
    Build allowed editable database-column names.

    Accepts both:
    - app/display names from config.py, like "TYPE"
    - raw db names, like "type"

    Also includes ORDER_EDITOR_EDITABLE_APP_COLUMNS as a safe fallback so the
    order editor does not fail if config.py is stale or partially updated.
    """
    allowed_app_columns = set(ORDER_EDITOR_EDITABLE_APP_COLUMNS)

    try:
        allowed_app_columns.update(EDITABLE_COLUMNS or [])
    except Exception:
        pass

    allowed_db_columns: set[str] = set()

    for column in allowed_app_columns:
        if column in SM_TO_DB_COLUMNS:
            allowed_db_columns.add(SM_TO_DB_COLUMNS[column])
        elif column in DB_TO_APP_COLUMNS:
            allowed_db_columns.add(column)

    return allowed_db_columns


def _column_to_db_column(column: str) -> str:
    """
    Convert either an app/display column name or a raw db column name into
    the database column name used by the loads table.
    """
    if column in SM_TO_DB_COLUMNS:
        return SM_TO_DB_COLUMNS[column]

    if column in DB_TO_APP_COLUMNS:
        return column

    raise ValueError(f"Unknown column from app: {column}")


def _normalize_date(value: Any) -> str | None:
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return None
    return parsed.strftime("%Y-%m-%d")


def _clean_value(column: str, value: Any) -> Any:
    if value is None:
        return None

    if isinstance(value, float) and pd.isna(value):
        return None

    if column in {"document_cutoff", "delivery_need_date", "load_date", "lfd"}:
        return _normalize_date(value)

    if column == "ready_for_profittools":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"true", "yes", "1", "ready"}

    if column == "rate":
        try:
            return float(str(value).replace("$", "").replace(",", "").strip())
        except Exception:
            return None

    text_value = str(value).strip()
    return text_value if text_value else None


_ENGINE_CACHE: dict[tuple[str, str], Engine] = {}

# Fail-closed guard for disposable QA, opt-in via CALITRANS_ALLOW_QA_DATA -
# the same convention already used by scripts/sample_data.py and
# web/e2e/fixtures/qa-sample-data.ts, which every disposable-QA caller
# already sets. CTMS-010 and the DATABASE_URL resolution-order fix above
# close the specific silent-switch failure mode, but resolution order
# alone is a config-correctness property, not a connection-time
# safeguard - this is the second, independent layer: whatever URL ends up
# here, by whatever path, is rejected before a connection is attempted
# unless it is the exact, positively acknowledged disposable target. When
# CALITRANS_ALLOW_QA_DATA is unset (every normal production/dev run) this
# function is a no-op - existing behavior for that case is unchanged.
_QA_ALLOW_ENV_VAR = "CALITRANS_ALLOW_QA_DATA"
_QA_ALLOW_VALUE = "YES_I_UNDERSTAND_QA_DATA_ONLY"
_QA_IDENTITY_ENV_VAR = "CALITRANS_QA_DATABASE_IDENTITY"
# Same tokens/rejections as scripts/sample_data.py's SAFE_NAME_TOKENS /
# generic-name rejection - kept as a separate literal here (not imported)
# because db_client.py is lower-level than scripts/ and must not import
# from it (same reasoning tests/integration/operations_inbox/harness.py
# already documents for its own copy of this convention).
_QA_SAFE_NAME_TOKENS = {"dev", "development", "test", "testing", "qa", "sandbox", "scratch", "disposable"}
_QA_REJECTED_DATABASE_NAMES = {"postgres", "production", "prod"}

# P1-2: a database-name/identity match alone does not prove the target is
# actually local - an operator (or a misconfigured env) could acknowledge
# a *remote* identity that happens to carry a qa-shaped name. Loopback
# literals only, no name resolution (no "localhost" - that requires a
# resolution step this guard has no way to verify is unpoisoned, and no
# suffix/substring match on any of these - exact string equality only).
_QA_ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "::1"}

# P1-1: libpq/psycopg2 accept several query parameters that change the
# actual connection target independently of the URL's own host/port/
# dbname - confirmed directly (see tests/test_database_url_safety.py):
# PGDialect_psycopg2.create_connect_args() merges url.query over the
# parsed authority, so `?host=`/`?hostaddr=`/`?port=`/`?dbname=` silently
# win even when the authority section shows a safe loopback address.
# `service=` is worse - it routes through a local pg_service.conf lookup
# that cannot be validated from the URL at all. Default-deny: only
# parameters with no ability to change the network/database target are
# ever allowed through in QA mode.
_QA_ALLOWED_QUERY_PARAMS = {"sslmode", "connect_timeout", "application_name", "client_encoding"}

# P1-3: none of the checks above touch libpq itself - psycopg2/libpq fill
# in ANY connection parameter not explicitly supplied from the matching
# PG* environment variable, with explicit > env var > compiled default
# precedence. host/port/dbname are always explicitly supplied by
# create_connect_args() below, so PGHOST/PGPORT/PGDATABASE cannot override
# them per libpq's own documented precedence - but hostaddr is never
# explicitly supplied today, so PGHOSTADDR (libpq's "connect to this raw
# IP, use `host` only for TLS name checking" override) would silently
# fill that gap. PGSERVICE/PGSERVICEFILE/PGSYSCONFDIR route through a
# pg_service.conf lookup this guard has no way to inspect from the URL at
# all - confirmed the right posture is reject, not attempt to validate.
# Checked at every get_engine() call (not cached), so a later change to
# any of these is caught the next time an engine is requested; hostaddr
# is additionally pinned explicitly (see get_engine()) so even the gap
# between engine creation and SQLAlchemy's lazy first connect cannot be
# used to reintroduce PGHOSTADDR's effect after this check has passed.
_QA_UNSAFE_LIBPQ_ENV_VARS = (
    "PGHOST",
    "PGHOSTADDR",
    "PGPORT",
    "PGDATABASE",
    "PGSERVICE",
    "PGSERVICEFILE",
    "PGSYSCONFDIR",
)


def database_identity(database_url: str) -> str:
    """Sanitized host[:port]/database identity - never a username,
    password, or the raw URL. Same shape as scripts/sample_data.py's
    target_identity(). Safe to put in log lines or exception messages;
    the raw database_url never is (requirement: never expose credentials
    or print full database URLs)."""
    url = make_url(database_url)
    host = (url.host or "local").lower()
    if ":" in host:
        host = f"[{host}]"
    port = f":{url.port}" if url.port else ""
    database = (url.database or "").strip("/")
    return f"{host}{port}/{database}"


def _enforce_qa_database_safety(database_url: str) -> str | None:
    """Returns the validated loopback host when the guard is active (so
    get_engine() can pin it as `hostaddr` - see there), or None when
    CALITRANS_ALLOW_QA_DATA is unset and this function is a no-op."""
    if os.environ.get(_QA_ALLOW_ENV_VAR) != _QA_ALLOW_VALUE:
        return None

    # P1-3: reject outright rather than attempt to validate - PGSERVICE/
    # PGSERVICEFILE/PGSYSCONFDIR cannot be inspected from the URL at all,
    # and PGHOST/PGHOSTADDR/PGPORT/PGDATABASE being present at all means
    # this process's environment is not the minimal, fully-explicit one
    # disposable QA requires. Names only in the message - never values,
    # which could themselves be or resemble credentials/hostnames worth
    # not echoing back.
    present_unsafe_vars = sorted(name for name in _QA_UNSAFE_LIBPQ_ENV_VARS if os.environ.get(name))
    if present_unsafe_vars:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but libpq connection-routing environment variable(s) "
            f"are also set ({', '.join(present_unsafe_vars)}) - these can override the "
            "connection endpoint independently of the validated URL. Refusing to connect."
        )

    try:
        url = make_url(database_url)
    except Exception:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the resolved database URL could not be parsed. Refusing to connect."
        ) from None

    database = (url.database or "").lower()
    host = (url.host or "").lower()
    if not database or not host:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the resolved database URL is missing a host or "
            "database name. Refusing to connect."
        )

    # Requirement: explicit host, port, AND database - a URL that omits
    # the port and relies on PostgreSQL's compiled-in default (5432) is
    # not fully explicit, and this guard's effective-port cross-check
    # below needs a real value to compare against, not an implicit one.
    if url.port is None:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the resolved database URL does not specify an "
            "explicit port. Refusing to connect."
        )

    # P1-1: reject any query parameter capable of changing the effective
    # host, port, database, socket, or service target before it ever
    # reaches engine creation. Default-deny, not a blacklist of known-bad
    # names - this also closes multi-host-via-query-string (host/hostaddr
    # are never on the allowlist regardless of value) without needing to
    # parse or special-case comma-separated host lists.
    rejected_params = sorted(set(url.query.keys()) - _QA_ALLOWED_QUERY_PARAMS)
    if rejected_params:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the resolved database URL carries connection "
            f"parameter(s) that can override the connection target ({', '.join(rejected_params)}). "
            "Refusing to connect."
        )

    # P1-2: exact loopback match only - no "localhost" (requires name
    # resolution this guard cannot verify is unpoisoned), no suffix or
    # substring match, remote hosts rejected unconditionally regardless
    # of how plausible the database name/identity looks.
    if host not in _QA_ALLOWED_LOOPBACK_HOSTS:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the resolved host is not an approved loopback "
            "address. Refusing to connect."
        )

    # Defense in depth for P1-1: verify what SQLAlchemy's dialect would
    # *actually* hand to the DBAPI driver, not just the parsed URL
    # fields above - catches any override vector this function's own
    # parameter allowlist did not anticipate (confirmed necessary: with
    # the allowlist alone removed, create_connect_args() was observed to
    # return a 'host' key disagreeing with url.host for a crafted query
    # string - see tests/test_database_url_safety.py).
    try:
        _, effective_kwargs = url.get_dialect()().create_connect_args(url)
    except Exception:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the effective connection arguments could not be "
            "determined. Refusing to connect."
        ) from None

    if "service" in effective_kwargs:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the effective connection routes through a "
            "pg_service.conf service name. Refusing to connect."
        )

    effective_host = str(effective_kwargs.get("host") or "").lower()
    if effective_host not in _QA_ALLOWED_LOOPBACK_HOSTS:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the effective connection host does not match an "
            "approved loopback address. Refusing to connect."
        )

    effective_port = effective_kwargs.get("port")
    if effective_port is not None and str(effective_port) != str(url.port or ""):
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the effective connection port disagrees with the "
            "validated URL. Refusing to connect."
        )

    effective_database = str(effective_kwargs.get("dbname") or "").lower()
    if effective_database != database:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the effective connection database disagrees with "
            "the validated URL. Refusing to connect."
        )

    identity = database_identity(database_url)
    if database in _QA_REJECTED_DATABASE_NAMES:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the resolved database ({identity}) has a "
            "generic/production-shaped name. Refusing to connect."
        )

    name_tokens = {token for token in re.split(r"[^a-z0-9]+", database) if token}
    if not (name_tokens & _QA_SAFE_NAME_TOKENS):
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but the resolved database ({identity}) has no "
            "dev/test/qa/sandbox/scratch/disposable marker. Refusing to connect."
        )

    expected_identity = os.environ.get(_QA_IDENTITY_ENV_VAR, "").strip().lower()
    if not expected_identity:
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but {_QA_IDENTITY_ENV_VAR} is not set to the exact "
            f"target ({identity}). Refusing to connect."
        )
    if expected_identity != identity.lower():
        raise RuntimeError(
            f"{_QA_ALLOW_ENV_VAR} is set but {_QA_IDENTITY_ENV_VAR} does not match the "
            "resolved target. Refusing to connect."
        )

    return effective_host


def require_disposable_qa_target(database_url: str) -> str:
    """Fail closed before opening a connection for destructive QA work."""
    if os.environ.get(_QA_ALLOW_ENV_VAR) != _QA_ALLOW_VALUE:
        raise RuntimeError(f"{_QA_ALLOW_ENV_VAR} must be explicitly acknowledged.")
    _enforce_qa_database_safety(database_url)
    return database_identity(database_url)


@contextmanager
def verified_destructive_test_connection(database_url: str) -> Iterator[Connection]:
    """Validate a separately provisioned, run-specific destructive test DB.

    Persistent QA cannot satisfy the random-name and pre-provisioned marker
    requirements. All existing URL/routing checks run before connecting.
    """
    import hmac

    require_disposable_qa_target(database_url)
    url = make_url(database_url)
    if url.port == 5433:
        raise RuntimeError("The persistent operational QA endpoint is reserved; refusing destructive tests.")
    database = (url.database or "").lower()
    match = re.fullmatch(r"calitrans_disposable_([0-9a-f]{32})", database)
    token = os.environ.get("CALITRANS_DESTRUCTIVE_TEST_TOKEN", "")
    if not match or not hmac.compare_digest(token, match.group(1)):
        raise RuntimeError("Destructive tests require a run-specific disposable database name and token.")
    try:
        connection = get_engine(database_url).connect()
    except Exception:
        raise RuntimeError("Disposable database marker could not be verified; refusing destructive tests.") from None
    with connection as conn:
        try:
            actual_name, marker = conn.execute(text(
                "select current_database(), token from calitrans_test_guard.identity where singleton"
            )).one()
        except Exception:
            raise RuntimeError("Disposable database marker could not be verified; refusing destructive tests.") from None
        if actual_name != database or not isinstance(marker, str) or not hmac.compare_digest(marker, token):
            raise RuntimeError("Disposable database identity or marker mismatch; refusing destructive tests.")
        yield conn


@contextmanager
def verified_destructive_test_transaction(database_url: str) -> Iterator[Connection]:
    with verified_destructive_test_connection(database_url) as conn:
        yield conn
        conn.commit()


def require_destructive_test_target(database_url: str) -> str:
    with verified_destructive_test_connection(database_url):
        return database_identity(database_url)


def _engine_cache_key(database_url: str, validated_qa_host: str | None) -> tuple[str, str]:
    """The cache key must encode which connection *policy* an engine was
    built under, not just the URL string - a bare-URL key let an engine
    created before QA mode was ever enabled (connect_args={}, no pinned
    hostaddr) be silently handed back after QA mode activated for that
    same URL, defeating the PGHOSTADDR pin entirely despite every
    validation check having correctly passed. Different policy
    (QA-inactive vs QA-active-with-this-host) is a different key, so
    activating/deactivating QA mode, or any later change that makes
    _enforce_qa_database_safety() resolve a different host for this URL,
    can only ever miss the cache and build a fresh, correctly-pinned
    engine under the new key - the old entry, if any, is simply never
    looked up again (not mutated - see get_engine()'s own note on why
    engines are never edited in place)."""
    return (database_url, validated_qa_host or "")


def get_engine(database_url: str | None = None) -> Engine:
    database_url = str(database_url or get_secret("DATABASE_URL") or "").strip()
    if not database_url:
        raise RuntimeError(
            f"DATABASE_URL is missing. Config source checked: {get_config_source('DATABASE_URL')}."
        )
    validated_qa_host = _enforce_qa_database_safety(database_url)
    cache_key = _engine_cache_key(database_url, validated_qa_host)
    engine = _ENGINE_CACHE.get(cache_key)
    if engine is None:
        # Pin hostaddr explicitly to the already-validated loopback host
        # whenever the QA guard ran - libpq treats an explicitly-supplied
        # connection parameter as higher priority than its matching PG*
        # environment variable, so this closes the PGHOSTADDR gap
        # (create_connect_args() never supplies hostaddr on its own)
        # permanently for this engine, regardless of any environment
        # change after this point - not just at the moment of this check.
        # An Engine's connect_args are fixed at construction and never
        # edited afterward (SQLAlchemy does not support mutating them in
        # place, and this function does not attempt to) - the
        # policy-aware cache key above, not a later patch to an existing
        # Engine, is what guarantees a QA-inactive engine is never handed
        # back once QA mode is active for the same URL.
        connect_args = {"hostaddr": validated_qa_host} if validated_qa_host else {}
        engine = create_engine(database_url, pool_pre_ping=True, future=True, connect_args=connect_args)
        _ENGINE_CACHE[cache_key] = engine
    return engine


def read_df(sql: str, params: dict[str, Any] | None = None) -> pd.DataFrame:
    with get_engine(get_secret("DATABASE_URL")).connect() as conn:
        return pd.read_sql(text(sql), conn, params=params or {})


def execute(sql: str, params: dict[str, Any] | None = None) -> None:
    with get_engine(get_secret("DATABASE_URL")).begin() as conn:
        conn.execute(text(sql), params or {})


@contextmanager
def transaction() -> Iterator[Connection]:
    """One connection/transaction for a multi-statement business command.

    Every statement run through the yielded connection commits together on
    a clean exit and rolls back together on any exception - callers must
    execute all writes for one command through this connection instead of
    calling module-level execute()/read_df() (each of which opens and
    commits its own separate transaction), or the command is not atomic.
    """
    with get_engine(get_secret("DATABASE_URL")).begin() as conn:
        yield conn


def column_exists(table: str, column: str) -> bool:
    """Real DB-state check for schema-readiness guards. A single round trip
    that lets ensure_*_schema() functions skip their idempotent-but-slow
    schema-migration statement chains once already applied, instead of
    relying only on an in-memory session flag that doesn't survive process
    restarts.

    Used only by the explicit migration/admin DDL path (ensure_*_schema()
    functions, scripts/run_migrations.py) - callers there already intend
    to run DDL if the column turns out to be missing, so collapsing every
    exception to "not found" is an acceptable, narrow simplification.
    Normal page-render/request-path readiness checks must use
    check_schema_readiness() instead, which does not make that
    assumption - see its docstring."""
    try:
        with get_engine(get_secret("DATABASE_URL")).connect() as conn:
            result = conn.execute(
                text(
                    "select 1 from information_schema.columns "
                    "where table_name = :table and column_name = :column limit 1"
                ),
                {"table": table, "column": column},
            )
            return result.first() is not None
    except Exception:
        return False


# Postgres SQLSTATE class prefixes: '08' = connection exception, '28' =
# invalid authorization, '42501' = insufficient_privilege. See
# https://www.postgresql.org/docs/current/errcodes-appendix.html
_CONNECTION_SQLSTATE_PREFIXES = ("08",)
_PERMISSION_SQLSTATES = {"42501"}
_PERMISSION_SQLSTATE_PREFIXES = ("28",)


@dataclass(frozen=True)
class SchemaReadiness:
    """Result of a non-mutating schema readiness check.

    `reason` is one of "ready", "schema_missing", "connection_error",
    "permission_error", or "unknown_error" - callers must not treat
    connection_error/permission_error/unknown_error as proof the schema
    is missing (that was the Phase 1 correction: column_exists() used to
    collapse every exception, including a dropped connection, into
    "column not found", which could make a render-path readiness check
    look like a fresh-install case when the real problem was network or
    credentials)."""

    ready: bool
    reason: str
    detail: str = ""


_SAFE_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def check_schema_readiness(table: str, column: str) -> SchemaReadiness:
    """Read-only readiness check for interactive render/request paths.

    Never runs DDL, and never assumes a connection failure or permission
    error means the schema is missing - each is reported as its own
    reason so the caller can show an accurate message (and, for
    connection/permission problems, must not suggest running migrations,
    since that wouldn't fix either).

    Uses PostgreSQL's information_schema on a real database, and SQLite's
    PRAGMA table_info on a sqlite:// URL (test doubles without a `.dialect`
    attribute - see tests/test_schema_readiness.py's _FakeEngine - fall
    through to the information_schema path unchanged, since `getattr`
    defaults dialect_name to ""). table/column are always internal,
    hardcoded literals from this codebase's own ensure_*_schema() call
    sites, never user input, but are still validated as safe identifiers
    before being interpolated into the PRAGMA statement, which - unlike
    information_schema's query - cannot bind them as parameters."""
    dialect_name = getattr(getattr(get_engine(get_secret("DATABASE_URL")), "dialect", None), "name", "")

    try:
        with get_engine(get_secret("DATABASE_URL")).connect() as conn:
            if dialect_name == "sqlite":
                if not (_SAFE_IDENTIFIER_RE.match(table) and _SAFE_IDENTIFIER_RE.match(column)):
                    raise ValueError(f"Unsafe identifier for PRAGMA table_info: table={table!r} column={column!r}")
                result = conn.exec_driver_sql(f"PRAGMA table_info({table})")
                found = any(row[1] == column for row in result)
            else:
                result = conn.execute(
                    text(
                        "select 1 from information_schema.columns "
                        "where table_name = :table and column_name = :column limit 1"
                    ),
                    {"table": table, "column": column},
                )
                found = result.first() is not None
            return SchemaReadiness(ready=found, reason="ready" if found else "schema_missing")
    except (OperationalError, ProgrammingError) as exc:
        pgcode = getattr(getattr(exc, "orig", None), "pgcode", None) or ""
        if pgcode in _PERMISSION_SQLSTATES or pgcode.startswith(_PERMISSION_SQLSTATE_PREFIXES):
            return SchemaReadiness(ready=False, reason="permission_error", detail=sanitize_message(str(exc)))
        if pgcode.startswith(_CONNECTION_SQLSTATE_PREFIXES) or isinstance(exc, OperationalError):
            return SchemaReadiness(ready=False, reason="connection_error", detail=sanitize_message(str(exc)))
        return SchemaReadiness(ready=False, reason="unknown_error", detail=sanitize_message(str(exc)))
    except Exception as exc:
        return SchemaReadiness(ready=False, reason="unknown_error", detail=sanitize_message(str(exc)))


class SchemaNotReadyError(RuntimeError):
    """Raised when runtime code needs a table/column that migrations have
    not created yet.

    Runtime/request/page/service execution must never run DDL to "fix"
    this itself - the required action is always `python
    scripts/run_migrations.py`, run by an operator as part of deployment,
    not a self-heal triggered by whichever request happens to hit the gap
    first. See docs/DATABASE_MIGRATIONS.md."""


def require_schema_ready(table: str, column: str, *, migration_hint: str) -> None:
    """Read-only guard for runtime code that depends on schema a specific
    migration is responsible for. Raises SchemaNotReadyError with an
    actionable message if that migration has not been applied; returns
    silently if it has. Never runs DDL itself."""
    readiness = check_schema_readiness(table, column)
    if readiness.ready:
        return

    if readiness.reason == "schema_missing":
        raise SchemaNotReadyError(
            f"Required schema is missing: {table}.{column}. Run "
            f"`python scripts/run_migrations.py` (see {migration_hint}) "
            "before using this feature."
        )

    # connection_error / permission_error / unknown_error: the real
    # problem is connectivity or permissions, not a missing migration -
    # do not tell the operator to run migrations, that would not fix it.
    raise SchemaNotReadyError(
        f"Could not verify required schema for {table}.{column} "
        f"({readiness.reason}): {readiness.detail}"
    )


class DispatchDatabaseClient:
    """Postgres-backed replacement for the previous Smartsheet client."""

    def get_sheet_as_dataframe(self, sheet_id: str | None = None) -> pd.DataFrame:
        # Compatibility method for older UI code.
        return self.rows_to_dataframe()

    def rows_to_dataframe(self) -> pd.DataFrame:
        df = read_df(
            """
            select
                id as _row_id,
                type,
                load_id,
                load_date,
                booking_number,
                reference_number,
                container_number,
                customer,
                port,
                warehouse,
                address,
                document_cutoff,
                delivery_need_date,
                lfd,
                status,
                driver_name,
                truck_assigned,
                chassis,
                size,
                billing_notes,
                dispatcher_notes,
                ready_for_profittools,
                rate,
                created_at,
                updated_at
            from loads
            order by updated_at desc, id desc
            """
        )

        if df.empty:
            return pd.DataFrame(columns=["_row_id"] + list(SM_TO_DB_COLUMNS.keys()))

        df = df.rename(columns=DB_TO_APP_COLUMNS)
        df["Created Date"] = df.get("created_at")
        return df

    def add_row(
        self,
        row_data: dict[str, Any],
        *,
        source_intake_id: int | None = None,
        conn: Connection | None = None,
    ):
        """Insert one loads row plus its creation status_events row.

        `conn` is optional and defaults to None, so every existing caller
        keeps its current one-call-one-transaction behavior unchanged. Pass
        an open connection (see db_client.transaction()) to run this insert
        as part of a larger multi-statement business command instead - the
        write then commits or rolls back with the rest of that command.

        `source_intake_id` is optional and defaults to None (existing
        manual/legacy callers are unaffected). Pass the order_intake row
        id that is creating this load to make creation idempotent: a
        second call with the same source_intake_id does not insert a
        second row - it resolves to the load created by the first call.
        This is enforced by ux_loads_source_intake_id (a partial unique
        index on loads.source_intake_id where not null - see
        database/loads_source_intake_idempotency_migration.sql), not by
        a Python-side existence check, so it holds under concurrent
        callers. The returned object's `.created` flag is False when an
        existing row was resolved this way instead of a new one being
        inserted."""
        db_data: dict[str, Any] = {}

        for app_col, db_col in SM_TO_DB_COLUMNS.items():
            db_data[db_col] = _clean_value(db_col, row_data.get(app_col))

        if not db_data.get("booking_number"):
            raise ValueError("Booking Number is required before creating a load.")

        _reject_unguarded_dispatch_write({k: v for k, v in db_data.items() if v is not None})

        columns = [col for col, val in db_data.items() if val is not None]
        placeholders = [f":{col}" for col in columns]
        insert_params = {col: db_data[col] for col in columns}

        if source_intake_id is not None:
            columns = columns + ["source_intake_id"]
            placeholders = placeholders + [":source_intake_id"]
            insert_params["source_intake_id"] = source_intake_id

            insert_sql = text(
                f"""
                insert into loads ({", ".join(columns)})
                values ({", ".join(placeholders)})
                on conflict (source_intake_id) where source_intake_id is not null
                do nothing
                returning id
                """
            )
        else:
            insert_sql = text(
                f"""
                insert into loads ({", ".join(columns)})
                values ({", ".join(placeholders)})
                returning id
                """
            )

        existing_by_source_sql = text("select id from loads where source_intake_id = :source_intake_id")
        audit_sql = text(
            """
            insert into status_events (load_id, new_status, notes, created_by)
            values (:load_id, :new_status, :notes, :created_by)
            """
        )

        class CreatedRow:
            def __init__(self, row_id: int, created: bool) -> None:
                self.id = row_id
                self.created = created

        def _run(active_conn: Connection) -> "CreatedRow":
            new_id = active_conn.execute(insert_sql, insert_params).scalar_one_or_none()

            if new_id is None:
                # ON CONFLICT ... DO NOTHING fired: a load for this
                # source_intake_id already exists from an earlier,
                # already-committed call - resolve and return it instead
                # of treating this as a failure.
                existing_id = active_conn.execute(
                    existing_by_source_sql, {"source_intake_id": source_intake_id}
                ).scalar_one()
                return CreatedRow(int(existing_id), created=False)

            active_conn.execute(
                audit_sql,
                {
                    "load_id": new_id,
                    "new_status": db_data.get("status") or "New",
                    "notes": "Load created",
                    "created_by": "streamlit",
                },
            )
            return CreatedRow(int(new_id), created=True)

        if conn is not None:
            return _run(conn)

        with get_engine(get_secret("DATABASE_URL")).begin() as own_conn:
            return _run(own_conn)

    def update_row_fields(
        self,
        row_id: int,
        updates: dict[str, Any],
        *,
        conn: Connection | None = None,
        created_by: str = "streamlit",
        expected_updated_at: Any = None,
        _dispatch_write_token: object | None = None,
    ) -> None:
        """Update editable columns on one loads row.

        `conn` is optional and defaults to None, so every existing caller
        keeps its current one-call-one-transaction behavior unchanged. Pass
        an open connection (see db_client.transaction()) to run this update
        as part of a larger multi-statement business command instead - the
        write then commits or rolls back with the rest of that command.

        `created_by` is recorded on the status_events audit row when this
        update changes status - defaults to the pre-existing literal
        "streamlit" for every caller that doesn't pass it (zero behavior
        change), but application-command callers pass the real
        AuthenticatedActor.actor so status_events reflects who actually
        made the change instead of a generic per-framework label.

        `expected_updated_at` is optional and defaults to None (existing
        callers keep today's blind last-write-wins behavior). Pass the
        row's `updated_at` value as loaded by the caller to enable an
        optimistic lock: the UPDATE only applies `WHERE ... AND updated_at
        = :expected_updated_at` too, so if another write already landed on
        this row since the caller loaded it, zero rows match and this
        raises application.exceptions.ConflictError instead of silently
        overwriting the newer write. Driver/truck assignment call sites
        pass this (see application/dispatch/commands.py and
        application/loads/commands.py) after a concurrent-assignment race
        (two dispatchers saving different drivers) was observed in
        production with the prior blind-write behavior."""
        allowed_db_columns = _editable_db_columns()
        db_updates: dict[str, Any] = {}

        for column, value in updates.items():
            # Never allow row/system identifiers to be updated.
            if column in {"id", "_row_id", "created_at", "updated_at", "Created Date"}:
                continue

            db_column = _column_to_db_column(column)

            if db_column not in allowed_db_columns:
                raise ValueError(
                    f"Columns not allowed to update from app: [{column}] "
                    f"| db_column={db_column} "
                    f"| allowed={sorted(allowed_db_columns)}"
                )

            db_updates[db_column] = _clean_value(db_column, value)

        if not db_updates:
            return

        # Driver/truck assignment changes get their own audit trail even
        # when status doesn't change - previously these writes left no
        # audit row at all (see status_events, which historically only
        # recorded status transitions).
        assignment_columns_touched = [c for c in ("driver_name", "truck_assigned") if c in db_updates]
        if assignment_columns_touched:
            # Legacy callers can bypass application commands, so maintenance
            # must also freeze their load-assignment projections.
            from application.assignments.flags import assert_owner_operator_writable
            assert_owner_operator_writable()
        if _dispatch_write_token is not _CANONICAL_DISPATCH_WRITE:
            _reject_unguarded_dispatch_write(db_updates)
        needs_current_row = bool(assignment_columns_touched) or "status" in db_updates

        current_row_sql = text("select status, driver_name, truck_assigned from loads where id = :id")
        where_clause = "where id = :id"
        if expected_updated_at is not None:
            where_clause += " and updated_at = :expected_updated_at"
        update_sql = text(
            f"""
            update loads
            set {", ".join(f"{column} = :{column}" for column in db_updates)},
                updated_at = now()
            {where_clause}
            """
        )
        audit_sql = text(
            """
            insert into status_events (load_id, old_status, new_status, notes, created_by)
            values (:load_id, :old_status, :new_status, :notes, :created_by)
            """
        )

        params = dict(db_updates)
        params["id"] = row_id
        if expected_updated_at is not None:
            params["expected_updated_at"] = expected_updated_at

        def _assignment_note(old_driver: Any, old_truck: Any) -> str:
            parts = []
            if "driver_name" in assignment_columns_touched and db_updates["driver_name"] != old_driver:
                parts.append(f"Driver Name '{old_driver or ''}' -> '{db_updates['driver_name'] or ''}'")
            if "truck_assigned" in assignment_columns_touched and db_updates["truck_assigned"] != old_truck:
                parts.append(f"Truck Assigned '{old_truck or ''}' -> '{db_updates['truck_assigned'] or ''}'")
            return "; ".join(parts)

        def _run(active_conn: Connection) -> None:
            old_status = None
            old_driver = None
            old_truck = None
            if needs_current_row:
                old_row = active_conn.execute(current_row_sql, {"id": row_id}).first()
                if old_row is not None:
                    old_status, old_driver, old_truck = old_row[0], old_row[1], old_row[2]

            result = active_conn.execute(update_sql, params)

            if expected_updated_at is not None and result.rowcount == 0:
                raise ConflictError(
                    f"Load {row_id} was updated by someone else since you loaded it. Reload and try again."
                )

            status_changed = "status" in db_updates and db_updates["status"] != old_status
            assignment_note = _assignment_note(old_driver, old_truck) if assignment_columns_touched else ""

            if status_changed:
                notes = "Status updated from Streamlit"
                if assignment_note:
                    notes += f"; {assignment_note}"
                active_conn.execute(
                    audit_sql,
                    {
                        "load_id": row_id,
                        "old_status": old_status,
                        "new_status": db_updates["status"],
                        "notes": notes,
                        "created_by": created_by,
                    },
                )
            elif assignment_note:
                active_conn.execute(
                    audit_sql,
                    {
                        "load_id": row_id,
                        "old_status": old_status,
                        "new_status": old_status,
                        "notes": assignment_note,
                        "created_by": created_by,
                    },
                )

        if conn is not None:
            _run(conn)
            return

        with get_engine(get_secret("DATABASE_URL")).begin() as own_conn:
            _run(own_conn)

    def attach_file_to_row(self, row_id: int, uploaded_file, source: str = "streamlit") -> None:
        storage_dir = Path(DOCUMENT_STORAGE_DIR)
        storage_dir.mkdir(parents=True, exist_ok=True)

        filename = Path(uploaded_file.name).name
        stored_filename = f"load_{row_id}_{filename}"
        file_path = storage_dir / stored_filename

        uploaded_file.seek(0)
        data = uploaded_file.read()
        file_path.write_bytes(data)

        execute(
            """
            insert into documents (load_id, document_type, filename, file_path, source)
            values (:load_id, :document_type, :filename, :file_path, :source)
            """,
            {
                "load_id": row_id,
                "document_type": "load_pdf",
                "filename": filename,
                "file_path": str(file_path),
                "source": source,
            },
        )
