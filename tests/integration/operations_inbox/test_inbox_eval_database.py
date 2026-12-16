"""EI-EVAL-01B database boundary: refusals before any write.

Skipped unless INBOX_CERTIFICATION_DATABASE_URL points at an acknowledged
scratch database (see harness.require_scratch_database_url). Under the
certified runner (scripts/certify_partitioned.py) this module gets its own
fresh database; every test here must leave the target exactly as it found
it. The end-to-end run is in test_inbox_eval_database_run.py."""
import hashlib
import os
import shutil
import subprocess

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from evaluation.inbox_eval import conditions
from evaluation.inbox_eval.context import load_context
from evaluation.inbox_eval.database_target import RUNNER_AUTHORIZATION_ENV, EvaluationTargetError
from evaluation.inbox_eval.dataset import REPO_ROOT, load_dataset, load_taxonomy

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires INBOX_CERTIFICATION_DATABASE_URL pointing at a disposable, acknowledged scratch database.",
)


@pytest.fixture(scope="module")
def setup():
    from tests.integration.operations_inbox.harness import require_scratch_database_url

    url = require_scratch_database_url()
    taxonomy = load_taxonomy(REPO_ROOT / "evaluation/taxonomy/inbox_v1.json")
    dataset = load_dataset(REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1.manifest.json", taxonomy)
    context = load_context(REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1_context.manifest.json", dataset)
    engine = create_engine(url, poolclass=NullPool, future=True)
    yield url, taxonomy, dataset, context, engine
    engine.dispose()


def _admin(engine):
    return engine.connect().execution_options(isolation_level="AUTOCOMMIT")


def _snapshot(url, engine):
    """pg_dump --create SHA-256 (schema, data, comment, settings) when a
    compatible pg_dump is installed, plus a SQL snapshot of every public
    table, every user schema and the database's settings."""
    dump = None
    parsed = make_url(url)
    if shutil.which("pg_dump"):
        result = subprocess.run(
            [shutil.which("pg_dump"), "--create", "--no-password", "--restrict-key=eieval01b", "-h", parsed.host,
             "-p", str(parsed.port), "-U", parsed.username, parsed.database],
            env={"PATH": os.environ.get("PATH", ""), "PGPASSWORD": parsed.password or ""}, capture_output=True)
        if result.returncode == 0:  # an older pg_dump refuses a newer server: SQL snapshot only
            dump = hashlib.sha256(result.stdout).hexdigest()
    with engine.connect() as conn:
        tables = conditions._fingerprint(conn) if conn.execute(text(
            "select count(*) from information_schema.tables where table_schema = 'public'")).scalar() else {}
        schemas = conn.execute(text("select array_agg(nspname::text order by nspname) from pg_namespace")).scalar()
        settings = conn.execute(text(
            "select array_agg(array_to_string(setconfig, ',')) from pg_db_role_setting s "
            "join pg_database d on d.oid = s.setdatabase where d.datname = current_database()")).scalar()
    return dump, tables, schemas, settings


def _run(setup, url):
    _, taxonomy, dataset, context, _ = setup
    return conditions.run_database(dataset, taxonomy, context, url, scenarios=("unique",))


requires_runner = pytest.mark.skipif(
    not os.environ.get(RUNNER_AUTHORIZATION_ENV),
    reason="needs the run-scoped authorization issued by scripts/certify_partitioned.py",
)


@requires_runner
@pytest.mark.parametrize("plant,remove", [
    # Operator records whose values match the evaluator's seed signatures,
    # including a load with a null load_id: refused as not fresh, untouched.
    ("create table operator_records (customer text, load_pk bigint, load_id text, booking text);"
     "insert into operator_records values ('Brazos Valley Furniture', 1001, 'CT-1001', 'HOU8847201'),"
     "('Operator Co', 1002, null, 'HOU9910345')",
     "drop table operator_records"),
    ("create schema operator_area", "drop schema operator_area"),
    ("alter database {db} set work_mem = '8MB'", "alter database {db} reset work_mem"),
])
def test_a_target_that_is_not_fresh_is_refused_without_mutation(setup, plant, remove):
    url, *_, engine = setup
    database = '"' + make_url(url).database + '"'
    with _admin(engine) as conn:
        for statement in plant.format(db=database).split(";"):
            conn.execute(text(statement))
    try:
        before = _snapshot(url, engine)
        with pytest.raises(EvaluationTargetError, match="not fresh"):
            _run(setup, url)
        assert _snapshot(url, engine) == before
    finally:
        with _admin(engine) as conn:
            conn.execute(text(remove.format(db=database)))


@pytest.mark.parametrize("override", ["dbname={db}", "database={db}", "options=-c%20search_path%3Dpublic",
                                      "host=127.0.0.1&dbname={db}", "hostaddr=127.0.0.1", "service=prod"])
def test_a_connection_option_override_is_refused_without_mutation(setup, override):
    url, *_, engine = setup
    overridden = url + ("&" if "?" in url else "?") + override.format(db=make_url(url).database)
    before = _snapshot(url, engine)
    with pytest.raises(EvaluationTargetError, match="unsupported connection parameters"):
        _run(setup, overridden)
    assert _snapshot(url, engine) == before


@pytest.mark.parametrize("variable", ["PGHOSTADDR", "PGHOST", "PGPORT", "PGDATABASE", "PGSERVICE", "PGOPTIONS"])
def test_routing_environment_is_refused_before_any_connection(setup, monkeypatch, variable):
    from sqlalchemy.engine import Engine

    url, *_, engine = setup
    before = _snapshot(url, engine)
    connections = []
    original_connect = Engine.connect
    monkeypatch.setattr(Engine, "connect", lambda self, *a, **k: connections.append(self.url) or
                        original_connect(self, *a, **k))
    monkeypatch.setenv(variable, "127.0.0.2")
    with pytest.raises(EvaluationTargetError, match=variable):
        _run(setup, url)
    monkeypatch.undo()
    assert connections == [] and _snapshot(url, engine) == before


def test_a_database_differing_only_by_case_is_not_acknowledged(setup, monkeypatch):
    """With the optional QA guard off, the shared harness gate compares names
    case-insensitively; the evaluator boundary does not."""
    url, *_, engine = setup
    other = make_url(url).database.upper()
    with _admin(engine) as conn:
        conn.execute(text(f'create database "{other}"'))
    try:
        monkeypatch.delenv("CALITRANS_ALLOW_QA_DATA", raising=False)
        monkeypatch.delenv("CALITRANS_QA_DATABASE_IDENTITY", raising=False)
        variant = make_url(url).set(database=other).render_as_string(hide_password=False)
        other_engine = create_engine(variant, poolclass=NullPool, future=True)
        before = _snapshot(variant, other_engine)
        with pytest.raises(EvaluationTargetError, match="case-sensitive"):
            _run(setup, variant)
        assert _snapshot(variant, other_engine) == before
        other_engine.dispose()
    finally:
        with _admin(engine) as conn:
            conn.execute(text(f'drop database "{other}" with (force)'))


def _spy_connections(monkeypatch):
    from sqlalchemy.engine import Engine

    connections = []
    original_connect = Engine.connect
    monkeypatch.setattr(Engine, "connect", lambda self, *a, **k: connections.append(self.url) or
                        original_connect(self, *a, **k))
    return connections


@pytest.mark.parametrize("forged", [
    None,                                   # direct evaluator execution, outside the runner
    "1", "true", "YES",                     # a user-settable flag is not authorization
    "{db}",                                 # no nonce
    "{db}:" + "a" * 63,                     # malformed nonce
    "{db}:" + "A" * 64,                     # malformed nonce (case)
    "other_database:" + "a" * 64,           # authorization for another database
    "{upper}:" + "a" * 64,                  # authorization for a database differing only by case
])
def test_execution_without_runner_authorization_is_refused_before_connecting(setup, monkeypatch, forged):
    """Runner boundary P2-A, reproduced at c08a1fe: a fresh database provisioned
    outside the runner was accepted, migrated and left seeded."""
    url, *_, engine = setup
    database = make_url(url).database
    before = _snapshot(url, engine)
    if forged is None:
        monkeypatch.delenv(RUNNER_AUTHORIZATION_ENV, raising=False)
    else:
        monkeypatch.setenv(RUNNER_AUTHORIZATION_ENV, forged.format(db=database, upper=database.upper()))
    connections = _spy_connections(monkeypatch)
    with pytest.raises(EvaluationTargetError, match="direct evaluator execution is not authorized"):
        _run(setup, url)
    monkeypatch.undo()
    assert connections == [] and _snapshot(url, engine) == before


def test_a_well_formed_authorization_not_issued_for_this_database_is_refused_read_only(setup, monkeypatch):
    """A guessed or replayed value names this database but does not match the
    label the runner stored on it: refused after a read-only check."""
    import secrets

    url, *_, engine = setup
    before = _snapshot(url, engine)
    monkeypatch.setenv(RUNNER_AUTHORIZATION_ENV, f"{make_url(url).database}:{secrets.token_hex(32)}")
    with pytest.raises(EvaluationTargetError, match="does not match the database's runner label"):
        _run(setup, url)
    monkeypatch.undo()
    assert _snapshot(url, engine) == before


@requires_runner
def test_the_runner_authorization_matches_this_database_label(setup):
    """Positive: the value issued for this partition matches the label the
    runner stored on exactly this database."""
    from evaluation.inbox_eval.database_target import require_runner_authorization, require_runner_label

    url, *_, engine = setup
    authorization = require_runner_authorization(make_url(url))
    with engine.connect() as conn:
        require_runner_label(conn, authorization)
