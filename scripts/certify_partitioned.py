"""Expanded PostgreSQL certification with per-module disposable databases.

Runs the whole test tree against one disposable PostgreSQL cluster without
letting test modules share database state:

  * every database-backed module (anything under tests/integration/, or any
    module reading MIGRATION_TEST_DATABASE_URL / INBOX_CERTIFICATION_DATABASE_URL)
    runs in its own pytest process against its own freshly created, verified
    empty database, with the usual certification environment (target URLs,
    acknowledged identity, QA mode). The database is dropped afterwards;
  * every other module runs once, in one pytest process, with no database
    or QA-mode variables at all.

Why: several database modules legitimately reshape their scratch database
(drop and recreate their tables, install or omit the full schema). In one
shared database they invalidate each other's preconditions; that is a
property of the shared run, not of the product (see PHASE_EI_PLAN.md,
"CTMS-DB-MIGRATION-RECOVERY").

The cluster is supplied by the caller (scripts/certify_expanded_suite.sh
starts a disposable PostgreSQL 17 container). The admin URL is read from
CERT_ADMIN_DATABASE_URL (never argv) and must point at a loopback address.
Before any database operation the run verifies the cluster (ARCH-31-03):
its system identifier must equal CERT_CLUSTER_SYSTEM_IDENTIFIER, which the
caller reads out of band from the cluster it started; the server address
the connection reaches must be loopback or, for a container behind a
published loopback port, exactly the private address the caller read out
of band from that container (CERT_EXPECTED_SERVER_ADDRESS); the role a
superuser; the cluster fresh
(maintenance databases only); and, with CERT_EXPECTED_POSTGRES_MAJOR, the
major version. Every partition database is dropped in a finally block,
also on failure, interruption or SIGTERM, and the run verifies that none
remains. A partition that executes no test (nothing collected, or all
skipped) fails. Database names carry the "disposable" marker the
certification harness requires. Credentials are never printed.

Usage:
    CERT_ADMIN_DATABASE_URL=postgresql://postgres:...@127.0.0.1:PORT/postgres \
        python scripts/certify_partitioned.py [--only PATH ...] [-- extra pytest args]
Exit code 0 when every partition passed, 1 otherwise.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.etree import ElementTree

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

REPO_ROOT = Path(__file__).resolve().parent.parent
DATABASE_MARKERS = ("MIGRATION_TEST_DATABASE_URL", "INBOX_CERTIFICATION_DATABASE_URL")
CERTIFICATION_VARIABLES = (
    "INBOX_CERTIFICATION_DATABASE_URL", "INBOX_CERTIFICATION_DATABASE_IDENTITY",
    "MIGRATION_TEST_DATABASE_URL", "CALITRANS_ALLOW_QA_DATA", "CALITRANS_QA_DATABASE_IDENTITY",
    "DATABASE_URL", "CERT_ADMIN_DATABASE_URL", "CERT_CLUSTER_SYSTEM_IDENTIFIER", "CERT_EXPECTED_SERVER_ADDRESS",
    "CERT_PARTITION_AUTHORIZATION", "CERT_PARTITION_SERVER",
)
# Run-scoped authorization for one partition database: "<database>:<random
# 256-bit hex>". Only its SHA-256 is stored on that database (a comment the
# runner writes right after creating it); the value itself is given only to
# that partition's pytest process, and any inherited value is stripped.
PARTITION_AUTHORIZATION = "CERT_PARTITION_AUTHORIZATION"
PARTITION_LABEL_PREFIX = "certify_partitioned:"
# The server this run verified, "<system identifier>@<server address>:<server
# port>" as PostgreSQL itself reports them, so that a partition can check it
# reached that server. Behind a published container port the server port
# differs from the URL's (Docker maps a random loopback port to 5432).
PARTITION_SERVER = "CERT_PARTITION_SERVER"


def partition_label(authorization: str) -> str:
    return PARTITION_LABEL_PREFIX + hashlib.sha256(authorization.encode()).hexdigest()
LIBPQ_ROUTING = ("PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD",
                 "PGSERVICE", "PGSERVICEFILE", "PGSYSCONFDIR", "PGOPTIONS")
LOOPBACK = {"127.0.0.1", "::1"}


def classify(paths: list[Path]) -> tuple[list[Path], list[Path]]:
    database, plain = [], []
    for path in sorted(paths):
        relative = path.relative_to(REPO_ROOT)
        source = path.read_text(encoding="utf-8", errors="replace")
        if relative.parts[:2] == ("tests", "integration") or any(m in source for m in DATABASE_MARKERS):
            database.append(relative)
        else:
            plain.append(relative)
    return database, plain


def _base_environment() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in CERTIFICATION_VARIABLES + LIBPQ_ROUTING}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


class ClusterRejected(RuntimeError):
    """The cluster is not the disposable cluster this run was started for."""


MAINTENANCE_DATABASES = {"postgres", "template0", "template1"}


def container_server_address(value: str | None) -> str | None:
    """Validate CERT_EXPECTED_SERVER_ADDRESS: the address a disposable
    container's PostgreSQL sees for connections arriving through its
    published loopback port (Docker forwards them over the bridge, so
    inet_server_addr() is the container's bridge address, not loopback).
    Only a single private, non-loopback, non-wildcard address is accepted."""
    if value is None or value == "":
        return None
    try:
        address = ipaddress.ip_address(value)
    except ValueError as error:
        raise ClusterRejected("CERT_EXPECTED_SERVER_ADDRESS is not an IP address") from error
    if address.is_loopback or address.is_unspecified or address.is_multicast or not address.is_private:
        raise ClusterRejected("CERT_EXPECTED_SERVER_ADDRESS must be a private container address")
    return str(address)


def verify_cluster(conn, expected_system_identifier: str, expected_major: int | None,
                   expected_server_address: str | None = None) -> int:
    """Before any database operation: prove the admin connection reaches
    the disposable cluster the caller just started, and that it is fresh.

    * system identifier (pg_control_system) equals the one the caller read
      from that cluster's own control data, out of band;
    * the server address of this connection is loopback, or exactly the
      container address the caller read from that container out of band
      (ARCH-31-03: Docker reports its bridge address, never loopback);
    * the role is a superuser (it creates and drops databases);
    * no database exists beyond the maintenance databases;
    * the major version matches, when one is expected.
    Returns the major version; raises ClusterRejected otherwise."""
    row = conn.execute(text("""
        select (select system_identifier::text from pg_control_system()) as system_identifier,
               host(inet_server_addr()) as address,
               (select rolsuper from pg_roles where rolname = current_user) as superuser,
               current_setting('server_version_num')::int / 10000 as major,
               array(select datname::text from pg_database order by 1) as databases
    """)).mappings().one()
    if row["system_identifier"] != expected_system_identifier:
        raise ClusterRejected("system identifier does not match the disposable cluster")
    allowed = LOOPBACK | ({expected_server_address} if expected_server_address else set())
    if row["address"] not in allowed:
        raise ClusterRejected("the admin connection reaches neither a loopback server address "
                              "nor the expected container address")
    if not row["superuser"]:
        raise ClusterRejected("the admin role is not a superuser")
    unexpected = sorted(set(row["databases"]) - MAINTENANCE_DATABASES)
    if unexpected:
        raise ClusterRejected(f"the cluster is not fresh: unexpected databases {unexpected}")
    if expected_major is not None and row["major"] != expected_major:
        raise ClusterRejected(f"PostgreSQL {row['major']}, expected {expected_major}")
    return row["major"]


def server_port_matches(server_address: str, server_port: int, connection_port: int) -> bool:
    """The server answers on the port connected to. The one exception is a
    container's published port: the server then reports its own port and a
    non-loopback address. On a loopback server any difference means that
    something forwarded the connection."""
    return server_port == connection_port or not ipaddress.ip_address(server_address).is_loopback


def server_identity(conn) -> tuple[str, str | None, int | None]:
    """(identity, address, port) of the server behind this connection, read-only."""
    row = conn.execute(text(
        "select (select system_identifier::text from pg_control_system()) as system_identifier,"
        " host(inet_server_addr()) as address, inet_server_port() as port")).mappings().one()
    return f"{row['system_identifier']}@{row['address']}:{row['port']}", row["address"], row["port"]


def verified_server(conn, connection_port: int) -> str:
    """The identity handed to the partitions; call on the connection
    verify_cluster() has just accepted (so the address is loopback or the
    declared container address)."""
    identity, address, port = server_identity(conn)
    if address is None or port is None or not server_port_matches(address, port, connection_port):
        raise ClusterRejected("a loopback server answers on another port than the admin URL's")
    return identity


def partition_outcome(returncode: int, junit_path: Path) -> tuple[bool, str]:
    """(passed, detail) for one pytest process. A partition must execute
    at least one test: no tests collected (exit 5), or every collected test
    skipped, means its database wiring is missing - a failure, never a
    pass."""
    executed = skipped = 0
    if junit_path.exists():
        root = ElementTree.parse(junit_path).getroot()
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        tests = sum(int(suite.get("tests", 0)) for suite in suites)
        skipped = sum(int(suite.get("skipped", 0)) for suite in suites)
        executed = tests - skipped
    if returncode not in (0, 5):
        return False, f"pytest exit {returncode}"
    if executed == 0:
        return False, f"no executed tests ({skipped} skipped)"
    return True, f"{executed} executed, {skipped} skipped"


def _pytest(files: list[Path], env: dict[str, str], extra: list[str], junit_path: Path) -> int:
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
               f"--junitxml={junit_path}", *extra, *map(str, files)]
    return subprocess.run(command, cwd=REPO_ROOT, env=env).returncode


def _drop(engine, name: str) -> None:
    with engine.connect() as conn:
        conn.execute(text(f'drop database if exists "{name}" with (force)'))


def _raise_on_signal(signum, _frame):
    raise SystemExit(128 + signum)


def run(admin_url: str, files: list[Path], extra: list[str], *, expected_system_identifier: str,
        expected_major: int | None = None, expected_server_address: str | None = None) -> int:
    admin = make_url(admin_url)
    try:
        expected_server_address = container_server_address(expected_server_address)
    except ClusterRejected as rejected:
        print(f"FAIL  {rejected}", file=sys.stderr)
        return 1
    if admin.host not in LOOPBACK:
        print("FAIL  CERT_ADMIN_DATABASE_URL must point at a loopback address.", file=sys.stderr)
        return 1
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, _raise_on_signal)          # so that cleanup below always runs
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    token = secrets.token_hex(8)
    prefix = f"calitrans_disposable_{token}_"
    created: list[str] = []
    results: list[tuple[str, bool, str, float]] = []
    cleanup_failed = False
    workdir = Path(tempfile.mkdtemp(prefix="ct-partitions-"))
    try:
        with engine.connect() as conn:
            major = verify_cluster(conn, expected_system_identifier, expected_major, expected_server_address)
            server = verified_server(conn, admin.port)
        print(f"Verified disposable cluster: PostgreSQL {major} at {admin.host}:{admin.port}, fresh")

        database_files, plain_files = classify(files)
        if plain_files:
            started = time.monotonic()
            junit = workdir / "plain.xml"
            code = _pytest(plain_files, _base_environment(), extra, junit)
            passed, detail = partition_outcome(code, junit)
            results.append((f"{len(plain_files)} modules without a database", passed, detail,
                            time.monotonic() - started))

        for index, module in enumerate(database_files):
            name = f"{prefix}{index}"
            created.append(name)                          # recorded before creation: always dropped
            with engine.connect() as conn:
                conn.execute(text(f'create database "{name}" template template0 encoding \'UTF8\' '
                                  "lc_collate 'en_US.UTF-8' lc_ctype 'en_US.UTF-8'"))
                authorization = f"{name}:{secrets.token_hex(32)}"
                conn.execute(text(f'comment on database "{name}" is :label'),
                             {"label": partition_label(authorization)})
            url = admin.set(database=name)
            started = time.monotonic()
            try:
                target = create_engine(url)
                try:
                    with target.connect() as conn:
                        tables = conn.execute(text(
                            "select count(*) from pg_tables "
                            "where schemaname not in ('pg_catalog', 'information_schema')")).scalar_one()
                finally:
                    target.dispose()
                if tables:
                    raise ClusterRejected(f"{name} is not empty")
                identity = f"{admin.host}:{admin.port}/{name}"
                env = _base_environment() | {
                    "INBOX_CERTIFICATION_DATABASE_URL": url.render_as_string(hide_password=False),
                    "INBOX_CERTIFICATION_DATABASE_IDENTITY": identity,
                    "MIGRATION_TEST_DATABASE_URL": url.render_as_string(hide_password=False),
                    "CALITRANS_QA_DATABASE_IDENTITY": identity,
                    "CALITRANS_ALLOW_QA_DATA": "YES_I_UNDERSTAND_QA_DATA_ONLY",
                    PARTITION_AUTHORIZATION: authorization,
                    PARTITION_SERVER: server,
                }
                junit = workdir / f"{index}.xml"
                code = _pytest([module], env, extra, junit)
                passed, detail = partition_outcome(code, junit)
            finally:
                _drop(engine, name)
            results.append((str(module), passed, detail, time.monotonic() - started))
    except ClusterRejected as exc:
        print(f"FAIL  cluster rejected: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            for name in created:
                _drop(engine, name)
            with engine.connect() as conn:
                leftover = conn.execute(text("select count(*) from pg_database where starts_with(datname, :p)"),
                                        {"p": prefix}).scalar_one()
            if leftover:
                cleanup_failed = True
                print(f"FAIL  {leftover} partition database(s) could not be removed", file=sys.stderr)
            else:
                print(f"Cleanup verified: {len(created)} partition database(s) removed")
        finally:
            engine.dispose()
            shutil.rmtree(workdir, ignore_errors=True)

    failed = [r for r in results if not r[1]]
    print("\nPartition results:")
    for label, passed, detail, seconds in results:
        print(f"  {'PASS' if passed else 'FAIL'}  {label}  ({detail}; {seconds:.1f}s)")
    print(f"{len(results) - len(failed)} of {len(results)} partitions passed.")
    return 1 if failed or not results or cleanup_failed else 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    extra: list[str] = []
    if "--" in argv:
        extra = argv[argv.index("--") + 1:]
        argv = argv[:argv.index("--")]
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", nargs="*", help="limit to these test files")
    args = parser.parse_args(argv)
    admin_url = os.environ.get("CERT_ADMIN_DATABASE_URL")
    system_identifier = os.environ.get("CERT_CLUSTER_SYSTEM_IDENTIFIER")
    if not admin_url or not system_identifier:
        print("FAIL  CERT_ADMIN_DATABASE_URL and CERT_CLUSTER_SYSTEM_IDENTIFIER are required.", file=sys.stderr)
        return 1
    major = os.environ.get("CERT_EXPECTED_POSTGRES_MAJOR")
    files = ([REPO_ROOT / p for p in args.only] if args.only
             else sorted((REPO_ROOT / "tests").rglob("test_*.py")))
    return run(admin_url, files, extra, expected_system_identifier=system_identifier,
               expected_major=int(major) if major else None,
               expected_server_address=os.environ.get("CERT_EXPECTED_SERVER_ADDRESS"))


if __name__ == "__main__":
    raise SystemExit(main())
