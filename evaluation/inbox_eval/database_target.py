"""The database boundary of the EI-EVAL-01B database condition.

The evaluator does not provision, isolate or tear down databases. The
certified disposable-cluster runner does (scripts/certify_partitioned.py,
under the PostgreSQL 17 wrapper scripts/certify_expanded_suite.sh): it
verifies the cluster (system identifier, server address, superuser, fresh),
gives each database test module its own freshly created, verified-empty
database with the certification environment, strips libpq routing
variables, and drops every database afterwards, verifying none remains.

Before any write, the evaluator only checks that it was handed such a
target, and refuses otherwise without mutating anything:

- the certification harness's unchanged scratch-database gate;
- the URL's connection configuration: PostgreSQL, explicit single host and
  port, a database, and only db_client's QA allow-list of query parameters
  (anything that could route elsewhere, such as dbname or hostaddr, is
  refused, never merged);
- exact acknowledgement: INBOX_CERTIFICATION_DATABASE_IDENTITY names this
  database exactly (database names are case-sensitive, as in PostgreSQL,
  whatever the optional QA guard does);
- no libpq routing environment variable;
- ``current_database()`` is the acknowledged database;
- runner authorization, before any connection: the run-scoped value
  CERT_PARTITION_AUTHORIZATION that the runner issues for exactly this
  database ("<database>:<random 256-bit hex>") must be present and name this
  database; direct evaluator execution outside the runner is refused here;
- after connecting, read-only: the database carries the runner's label for
  that value (the SHA-256 the runner stores on it when creating it);
- the database is fresh: no user schema objects, extensions or
  database-level settings. An ordinary shared or previously used database
  is refused; ownership of rows is never inferred.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re

IDENTITY_ENV_VAR = "INBOX_CERTIFICATION_DATABASE_IDENTITY"
# libpq reads these when a parameter is not given explicitly (PGHOSTADDR even
# when host is given), so they could redirect a connection.
ROUTING_ENV = ("PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGSERVICE", "PGSERVICEFILE", "PGSYSCONFDIR",
               "PGOPTIONS", "PGTARGETSESSIONATTRS", "PGLOADBALANCEHOSTS")
RUNNER = "scripts/certify_partitioned.py"
# Must match scripts/certify_partitioned.py (PARTITION_AUTHORIZATION,
# PARTITION_LABEL_PREFIX); a test pins the two together.
RUNNER_AUTHORIZATION_ENV = "CERT_PARTITION_AUTHORIZATION"
RUNNER_LABEL_PREFIX = "certify_partitioned:"
_AUTHORIZATION = re.compile(r"(?P<database>[^:\s]+):(?P<nonce>[0-9a-f]{64})")


class EvaluationTargetError(RuntimeError):
    """The target is not a fresh, runner-provisioned disposable database."""


def sanitized_connection(acknowledged_url: str):
    """The URL's connection configuration, explicitly validated and rebuilt."""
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


def require_exact_acknowledgement(url) -> None:
    """Host names compare case-insensitively; database names do not."""
    expected = os.environ.get(IDENTITY_ENV_VAR, "").strip()
    host_port, _, database = expected.rpartition("/")
    if host_port.lower() != f"{url.host.lower()}:{url.port}" or database != url.database:
        raise EvaluationTargetError(
            f"{IDENTITY_ENV_VAR} does not name this database exactly (database names are case-sensitive); "
            "nothing was written")


def require_no_routing_environment() -> None:
    present = [name for name in ROUTING_ENV if os.environ.get(name)]
    if present:
        raise EvaluationTargetError("libpq routing environment variables are set (" + ", ".join(present)
                                    + "); they can redirect the connection. Nothing was written.")


def require_runner_authorization(url) -> str:
    """Before any connection: the runner's run-scoped authorization for
    exactly this database. Returns it."""
    value = os.environ.get(RUNNER_AUTHORIZATION_ENV, "")
    match = _AUTHORIZATION.fullmatch(value)
    if not match or match["database"] != url.database:
        raise EvaluationTargetError(
            f"direct evaluator execution is not authorized: the database condition runs only in a database "
            f"provisioned by the certified runner ({RUNNER}), which issues {RUNNER_AUTHORIZATION_ENV} for that "
            "database. Nothing was connected or written.")
    return value


def require_runner_label(conn, authorization: str) -> None:
    """Read-only: the connected database carries the runner's label for this
    authorization (only its SHA-256 is stored on the database)."""
    from sqlalchemy import text

    label = conn.execute(text("select shobj_description(oid, 'pg_database') from pg_database "
                              "where datname = current_database()")).scalar()
    expected = RUNNER_LABEL_PREFIX + hashlib.sha256(authorization.encode()).hexdigest()
    if not hmac.compare_digest(str(label or ""), expected):
        raise EvaluationTargetError(
            f"{RUNNER_AUTHORIZATION_ENV} does not match the database's runner label: this database was not "
            f"provisioned for this run by {RUNNER}. Nothing was written.")


def require_current_database(conn, expected: str) -> None:
    from sqlalchemy import text

    if conn.execute(text("select current_database()")).scalar() != expected:
        raise EvaluationTargetError("connected to a different database than the one acknowledged; "
                                    "nothing was written")


_FRESHNESS = """
    select
      (select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace
        where n.nspname not in ('pg_catalog', 'information_schema')
          and n.nspname not like 'pg\\_toast%' and n.nspname not like 'pg\\_temp%') as relations,
      (select count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace
        where n.nspname not in ('pg_catalog', 'information_schema')) as routines,
      (select count(*) from pg_type t join pg_namespace n on n.oid = t.typnamespace
        where n.nspname not in ('pg_catalog', 'information_schema')
          and n.nspname not like 'pg\\_toast%' and n.nspname not like 'pg\\_temp%') as types,
      (select count(*) from pg_namespace
        where nspname not in ('public', 'pg_catalog', 'information_schema')
          and nspname not like 'pg\\_toast%' and nspname not like 'pg\\_temp%') as schemas,
      (select count(*) from pg_extension where extname <> 'plpgsql') as extensions,
      (select count(*) from pg_db_role_setting s join pg_database d on d.oid = s.setdatabase
        where d.datname = current_database()) as database_settings
"""


def require_fresh(conn) -> None:
    """Refuse (read-only) anything but a fresh, empty database."""
    from sqlalchemy import text

    found = {key: value for key, value in conn.execute(text(_FRESHNESS)).mappings().one().items() if value}
    if found:
        listed = ", ".join(f"{key} ({value})" for key, value in found.items())
        raise EvaluationTargetError(
            f"the database is not fresh: {listed}. The database condition runs only in a fresh database "
            f"provisioned by the certified runner ({RUNNER}); nothing was written.")


def validated_target(url: str):
    """Every check that needs no connection, in order; returns the
    sanitized connection URL and the runner authorization."""
    from tests.integration.operations_inbox.harness import require_scratch_database_url

    target = sanitized_connection(require_scratch_database_url(url))
    require_exact_acknowledgement(target)
    require_no_routing_environment()
    return target, require_runner_authorization(target)


def require_authorized_fresh_target(conn, database: str, authorization: str) -> None:
    """Every read-only check on the connected target, before any write."""
    require_current_database(conn, database)
    require_runner_label(conn, authorization)
    require_fresh(conn)
