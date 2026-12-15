"""EI-EVAL-01B on a disposable PostgreSQL server. Skipped unless
INBOX_CERTIFICATION_DATABASE_URL points at an acknowledged scratch database
(see harness.require_scratch_database_url). The evaluator must never touch
that database: it creates, uses and drops its own."""
import hashlib
import os
import shutil
import subprocess
import sys

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from evaluation.inbox_eval import conditions
from evaluation.inbox_eval.context import load_context
from evaluation.inbox_eval.dataset import REPO_ROOT, load_dataset, load_taxonomy
from evaluation.inbox_eval.fresh_database import NAME_PREFIX, EvaluationTargetError, evaluator_database

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires INBOX_CERTIFICATION_DATABASE_URL pointing at a disposable, acknowledged scratch database.",
)

@pytest.fixture(scope="module")
def setup():
    from tests.integration.operations_inbox.harness import require_scratch_database_url, reset_scratch_schema

    url = require_scratch_database_url()
    reset_scratch_schema(url)  # idempotent; the operator records below need the tables
    taxonomy = load_taxonomy(REPO_ROOT / "evaluation/taxonomy/inbox_v1.json")
    dataset = load_dataset(REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1.manifest.json", taxonomy)
    context = load_context(REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1_context.manifest.json", dataset)
    engine = create_engine(url, poolclass=NullPool, future=True)
    yield url, taxonomy, dataset, context, engine
    engine.dispose()


def _fingerprint(engine):
    with engine.connect() as conn:
        return conditions._fingerprint(conn)


def _evaluator_databases(engine):
    with engine.connect() as conn:
        return conn.execute(text("select datname from pg_database where starts_with(datname, :p)"), {"p": NAME_PREFIX}).scalars().all()


@pytest.fixture
def operator_records(setup):
    """Final P2-01 finding A: unrelated records whose values match the
    evaluator's seed signatures exactly (customer name, load id, booking,
    CT- load_id), and one with a null load_id."""
    *_, engine = setup
    rows = [(1001, "CT-1001", "HOU8847201", "Brazos Valley Furniture"),
            (9001, "CT-9001", "HOU7700101", "Brazos Valley Furniture"),
            (1002, None, "HOU9910345", "Operator Co")]
    with engine.begin() as conn:
        existing = conn.execute(text("select count(*) from loads where id = any(:ids)"),
                                {"ids": [r[0] for r in rows]}).scalar()
        if existing:
            pytest.skip("the scratch database already holds loads with these ids")
        customer_pk = conn.execute(text("insert into customers (company_name) values ('Brazos Valley Furniture') "
                                        "returning id")).scalar()
        for load_pk, load_id, booking, customer in rows:
            conn.execute(text("insert into loads (id, load_id, booking_number, customer, status) "
                              "values (:id, :load_id, :booking, :customer, 'Dispatched')"),
                         {"id": load_pk, "load_id": load_id, "booking": booking, "customer": customer})
    yield [r[0] for r in rows], customer_pk
    with engine.begin() as conn:  # only the rows this fixture inserted, by primary key
        conn.execute(text("delete from loads where id = any(:ids)"), {"ids": [r[0] for r in rows]})
        conn.execute(text("delete from customers where id = :id"), {"id": customer_pk})


def test_matching_signature_operator_records_survive_a_database_run(setup, operator_records):
    url, taxonomy, dataset, context, engine = setup
    before = _fingerprint(engine)
    rows, audit = conditions.run_database(dataset, taxonomy, context, url, scenarios=("unique", "conflicting"))
    assert _fingerprint(engine) == before  # the acknowledged database is never written
    load_pks, customer_pk = operator_records
    with engine.connect() as conn:
        assert conn.execute(text("select count(*) from loads where id = any(:ids)"), {"ids": load_pks}).scalar() == 3
        assert conn.execute(text("select company_name from customers where id = :id"),
                            {"id": customer_pk}).scalar() == "Brazos Valley Furniture"
    assert audit["cleanup"] == {"evaluator_database_dropped": True, "evaluator_database_absent": True,
                                "verified": True}
    assert audit["mutations_detected"] == 0 and len(rows["unique"]) == len(dataset.items)
    # The pipeline really read the evaluator's database (not "lookup unavailable"),
    # and links exactly the expected loads, as in the committed results (17/17).
    context_of = {r["id"]: (r["expected_load_id"], r["predicted"]["context"]) for r in rows["unique"]}
    assert not [i for i, (_, c) in context_of.items() if c["routing_basis"] == "lookup_unavailable"]
    links = {i: c["final_load_id"] for i, (_, c) in context_of.items() if c["final_load_id"] is not None}
    assert len(links) == 17 and all(load == context_of[i][0] for i, load in links.items())
    assert _evaluator_databases(engine) == []


def test_an_existing_target_name_is_refused_and_left_untouched(setup):
    url, *_, engine = setup
    name = NAME_PREFIX + "taken0001"
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text(f'create database "{name}"'))
    try:
        with pytest.raises(EvaluationTargetError, match="never reused"):
            with evaluator_database(url, token="taken0001"):
                pytest.fail("a previously used target was accepted")
        assert _evaluator_databases(engine) == [name]  # not dropped: the evaluator did not create it
    finally:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'drop database "{name}"'))


def test_a_role_without_createdb_is_refused_without_writes(setup):
    url, *_, engine = setup
    role = "ei_eval_nocreatedb"
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text(f"create role {role} login password 'x' nocreatedb"))
        conn.execute(text(f'grant connect on database "{make_url(url).database}" to {role}'))
    try:
        before = _fingerprint(engine)
        limited = make_url(url).set(username=role, password="x").render_as_string(hide_password=False)
        with pytest.raises(EvaluationTargetError, match="CREATEDB"):
            with evaluator_database(limited):
                pytest.fail("created a database without CREATEDB")
        assert _fingerprint(engine) == before and _evaluator_databases(engine) == []
    finally:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'revoke connect on database "{make_url(url).database}" from {role}'))
            conn.execute(text(f"drop role {role}"))


def test_the_evaluator_database_is_fresh_empty_and_dropped(setup):
    url, *_, engine = setup
    with evaluator_database(url) as (eval_url, lifecycle):
        name = make_url(eval_url).database
        assert name.startswith(NAME_PREFIX)
        assert _evaluator_databases(engine) == [name]
        fresh = create_engine(eval_url, poolclass=NullPool, future=True)
        with fresh.connect() as conn:
            assert conn.execute(text("select count(*) from information_schema.tables "
                                     "where table_schema = 'public'")).scalar() == 0
        fresh.dispose()
    assert lifecycle == {"created": True, "dropped": True, "absent_after_drop": True}
    assert _evaluator_databases(engine) == []


def _dump_sha256(url):
    """SHA-256 of pg_dump --create: schema, data, database comment and settings
    (a fixed --restrict-key, since pg_dump otherwise writes a random one)."""
    parsed = make_url(url)
    dump = subprocess.run(
        [shutil.which("pg_dump"), "--create", "--no-password", "--restrict-key=eieval01b", "-h", parsed.host, "-p", str(parsed.port),
         "-U", parsed.username, parsed.database],
        env={"PATH": os.environ.get("PATH", ""), "PGPASSWORD": parsed.password or ""},
        check=True, capture_output=True)
    return hashlib.sha256(dump.stdout).hexdigest()


@pytest.mark.skipif(not shutil.which("pg_dump"), reason="pg_dump is not installed")
@pytest.mark.parametrize("override", ["dbname={db}", "database={db}", "options=-c%20search_path%3Dpublic",
                                      "host=127.0.0.1&dbname={db}"])
def test_a_connection_option_override_is_refused_and_the_acknowledged_database_is_byte_identical(setup, override):
    """Boundary review A: at 4c9f9fb, ?dbname=<acknowledged> made the run
    migrate and evaluate inside the acknowledged database."""
    url, taxonomy, dataset, context, engine = setup
    overridden = url + ("&" if "?" in url else "?") + override.format(db=make_url(url).database)
    before = _dump_sha256(url)
    with pytest.raises(EvaluationTargetError, match="unsupported connection parameters"):
        conditions.run_database(dataset, taxonomy, context, overridden, scenarios=("unique",))
    assert _dump_sha256(url) == before
    assert _evaluator_databases(engine) == []


class _Injected(RuntimeError):
    pass


def _fail_on(monkeypatch, prefix):
    """Raise on the first SQL statement starting with ``prefix``."""
    from sqlalchemy.engine import Connection

    original = Connection.execute

    def execute(self, statement, *args, **kwargs):
        if str(statement).strip().lower().startswith(prefix):
            raise _Injected(prefix)
        return original(self, statement, *args, **kwargs)

    monkeypatch.setattr(Connection, "execute", execute)


@pytest.mark.parametrize("prefix,created", [
    ("select pg_postmaster_start_time", False),          # before CREATE DATABASE
    ("select oid from pg_database", True),               # after CREATE, before the oid is recorded
    ("comment on database", True),                       # after CREATE, before labelling (4c9f9fb orphan)
    ("select count(*) from information_schema.tables", True),  # after labelling, during verification
])
def test_failures_around_creation_leave_no_evaluator_database(setup, monkeypatch, prefix, created):
    """Boundary review C: cleanup responsibility starts when CREATE DATABASE
    succeeds, so a failure before or after labelling leaves nothing behind."""
    url, *_, engine = setup
    _fail_on(monkeypatch, prefix)
    with pytest.raises(_Injected):
        with evaluator_database(url):
            pytest.fail("yielded despite the injected failure")
    monkeypatch.undo()
    assert _evaluator_databases(engine) == []


def test_a_failure_inside_the_run_leaves_no_evaluator_database(setup):
    url, *_, engine = setup
    with pytest.raises(_Injected):
        with evaluator_database(url) as (eval_url, lifecycle):
            raise _Injected("during evaluation")
    assert lifecycle == {"created": True, "dropped": True, "absent_after_drop": True}
    assert _evaluator_databases(engine) == []


def test_cleanup_never_drops_a_database_it_did_not_create(setup, monkeypatch):
    """A same-named database swapped in after creation (different oid, other
    label) is left alone, and the run reports it as not dropped."""
    url, *_, engine = setup
    swapped = None
    with pytest.raises(_Injected):
        with evaluator_database(url) as (eval_url, lifecycle):
            swapped = make_url(eval_url).database
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(text(f'drop database "{swapped}" with (force)'))
                conn.execute(text(f'create database "{swapped}"'))
                conn.execute(text(f"comment on database \"{swapped}\" is 'operator database'"))
            raise _Injected("after the swap")
    try:
        assert lifecycle["dropped"] is False and lifecycle["absent_after_drop"] is False
        assert _evaluator_databases(engine) == [swapped]
    finally:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'drop database "{swapped}"'))


def test_context_evaluation_reproduces_committed_results_with_verified_cleanup(setup, capsys):
    """Full --check; other suites' records in the acknowledged database no
    longer matter, because the evaluator never uses it."""
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import evaluate_inbox_context

    assert evaluate_inbox_context.main(["--check"]) == 0 or pytest.fail(capsys.readouterr().err)
