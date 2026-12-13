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
Database names carry the "disposable" marker the certification harness
requires. Credentials are never printed.

Usage:
    CERT_ADMIN_DATABASE_URL=postgresql://postgres:...@127.0.0.1:PORT/postgres \
        python scripts/certify_partitioned.py [--only PATH ...] [-- extra pytest args]
Exit code 0 when every partition passed, 1 otherwise.
"""
from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

REPO_ROOT = Path(__file__).resolve().parent.parent
DATABASE_MARKERS = ("MIGRATION_TEST_DATABASE_URL", "INBOX_CERTIFICATION_DATABASE_URL")
CERTIFICATION_VARIABLES = (
    "INBOX_CERTIFICATION_DATABASE_URL", "INBOX_CERTIFICATION_DATABASE_IDENTITY",
    "MIGRATION_TEST_DATABASE_URL", "CALITRANS_ALLOW_QA_DATA", "CALITRANS_QA_DATABASE_IDENTITY",
    "DATABASE_URL", "CERT_ADMIN_DATABASE_URL",
)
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


def _pytest(files: list[Path], env: dict[str, str], extra: list[str]) -> int:
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *extra, *map(str, files)]
    return subprocess.run(command, cwd=REPO_ROOT, env=env).returncode


def run(admin_url: str, files: list[Path], extra: list[str]) -> int:
    admin = make_url(admin_url)
    if admin.host not in LOOPBACK:
        print("FAIL  CERT_ADMIN_DATABASE_URL must point at a loopback address.", file=sys.stderr)
        return 1
    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        version = conn.execute(text("select current_setting('server_version_num')::int / 10000")).scalar_one()
    print(f"Certification cluster: PostgreSQL {version} at {admin.host}:{admin.port}")

    database_files, plain_files = classify(files)
    results: list[tuple[str, int, float]] = []

    started = time.monotonic()
    code = _pytest(plain_files, _base_environment(), extra) if plain_files else 0
    results.append((f"{len(plain_files)} modules without a database", code, time.monotonic() - started))

    token = secrets.token_hex(8)
    for index, module in enumerate(database_files):
        name = f"calitrans_disposable_{token}_{index}"
        with engine.connect() as conn:
            conn.execute(text(f'create database "{name}" template template0 encoding \'UTF8\' '
                              "lc_collate 'en_US.UTF-8' lc_ctype 'en_US.UTF-8'"))
        url = admin.set(database=name)
        target = create_engine(url)
        try:
            with target.connect() as conn:
                tables = conn.execute(text("select count(*) from pg_tables "
                                           "where schemaname not in ('pg_catalog', 'information_schema')")).scalar_one()
            if tables:
                raise RuntimeError(f"{name} is not empty")
        finally:
            target.dispose()
        identity = f"{admin.host}:{admin.port}/{name}"
        env = _base_environment() | {
            "INBOX_CERTIFICATION_DATABASE_URL": url.render_as_string(hide_password=False),
            "INBOX_CERTIFICATION_DATABASE_IDENTITY": identity,
            "MIGRATION_TEST_DATABASE_URL": url.render_as_string(hide_password=False),
            "CALITRANS_QA_DATABASE_IDENTITY": identity,
            "CALITRANS_ALLOW_QA_DATA": "YES_I_UNDERSTAND_QA_DATA_ONLY",
        }
        started = time.monotonic()
        try:
            code = _pytest([module], env, extra)
        finally:
            with engine.connect() as conn:
                conn.execute(text(f'drop database "{name}" with (force)'))
        results.append((str(module), code, time.monotonic() - started))

    engine.dispose()
    failed = [r for r in results if r[1] not in (0, 5)]          # 5: no tests collected
    print("\nPartition results:")
    for label, code, seconds in results:
        print(f"  {'PASS' if code in (0, 5) else 'FAIL'}  {label}  ({seconds:.1f}s)")
    print(f"{len(results) - len(failed)} of {len(results)} partitions passed.")
    return 1 if failed else 0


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
    if not admin_url:
        print("FAIL  CERT_ADMIN_DATABASE_URL is not set.", file=sys.stderr)
        return 1
    files = ([REPO_ROOT / p for p in args.only] if args.only
             else sorted((REPO_ROOT / "tests").rglob("test_*.py")))
    return run(admin_url, files, extra)


if __name__ == "__main__":
    raise SystemExit(main())
