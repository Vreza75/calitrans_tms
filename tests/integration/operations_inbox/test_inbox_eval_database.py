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
    assert lifecycle == {"created": True, "dropped": True, "absent_after_drop": True, "unresolved": None}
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


def _admin(engine):
    return engine.connect().execution_options(isolation_level="AUTOCOMMIT")


def _drop_all(engine, names):
    with _admin(engine) as conn:
        for name in names:
            conn.execute(text(f'drop database if exists "{name}" with (force)'))


@pytest.mark.parametrize("prefix", [
    "select pg_postmaster_start_time",                # before CREATE DATABASE
    "comment on database",                            # after CREATE and the oid, before labelling
    "select count(*) from information_schema.tables",  # after labelling, during verification
])
def test_failures_around_creation_leave_no_evaluator_database(setup, monkeypatch, prefix):
    """Boundary review C: once the oid is recorded, a failure before or after
    labelling still drops the database the run created."""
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
    assert lifecycle == {"created": True, "dropped": True, "absent_after_drop": True, "unresolved": None}
    assert _evaluator_databases(engine) == []


def test_an_unknown_oid_preserves_a_replacement_and_keeps_the_original_failure(setup, monkeypatch):
    """Safety closure A, reproduced at a947559: the run fails before it
    records the oid, and meanwhile its database is renamed away and a
    replacement created under its name. The replacement was dropped. Now
    nothing is dropped, the original failure is raised and the unresolved
    cleanup is reported on it."""
    from sqlalchemy.engine import Connection

    url, *_, engine = setup
    original = Connection.execute
    names = {}

    def execute(self, statement, *args, **kwargs):
        sql = str(statement).strip().lower()
        if sql.startswith("create database"):
            names["evaluator"] = str(statement).split('"')[1]
        if sql.startswith("select oid from pg_database") and "evaluator" in names and "moved" not in names:
            names["moved"] = "operator_moved_" + names["evaluator"][-12:]
            with _admin(engine) as conn:
                original(conn, text(f'alter database "{names["evaluator"]}" rename to "{names["moved"]}"'))
                original(conn, text(f'create database "{names["evaluator"]}"'))
                original(conn, text(f"comment on database \"{names['evaluator']}\" is 'replacement'"))
            raise _Injected("before the oid is recorded")
        return original(self, statement, *args, **kwargs)

    monkeypatch.setattr(Connection, "execute", execute)
    try:
        with pytest.raises(_Injected) as failure:
            with evaluator_database(url):
                pytest.fail("yielded despite the injected failure")
        monkeypatch.undo()
        assert any("cleanup unresolved" in note and "oid was never recorded" in note
                   for note in getattr(failure.value, "__notes__", ()))
        with engine.connect() as conn:
            assert conn.execute(text("select shobj_description(oid, 'pg_database') from pg_database "
                                     "where datname = :n"), {"n": names["evaluator"]}).scalar() == "replacement"
            assert conn.execute(text("select count(*) from pg_database where datname = :n"),
                                {"n": names["moved"]}).scalar() == 1
    finally:
        monkeypatch.undo()
        _drop_all(engine, [names.get("evaluator", "-"), names.get("moved", "-")])


@pytest.mark.parametrize("body_fails", [False, True])
def test_rename_and_replace_after_creation_drops_nothing(setup, body_fails):
    """Safety closure A: with the oid recorded, a rename-and-replace between
    creation and cleanup leaves both databases in place. A successful run
    raises CleanupUnresolvedError; a failed run keeps its own failure and
    carries the cleanup report as a note."""
    from evaluation.inbox_eval.fresh_database import CleanupUnresolvedError

    url, *_, engine = setup
    names = {}
    expected = _Injected if body_fails else CleanupUnresolvedError
    try:
        with pytest.raises(expected) as raised:
            with evaluator_database(url) as (eval_url, lifecycle):
                names["evaluator"] = make_url(eval_url).database
                names["moved"] = "operator_moved_" + names["evaluator"][-12:]
                with _admin(engine) as conn:
                    conn.execute(text(f'alter database "{names["evaluator"]}" rename to "{names["moved"]}"'))
                    conn.execute(text(f'create database "{names["evaluator"]}"'))
                if body_fails:
                    raise _Injected("after the rename and replace")
        report = str(raised.value) if not body_fails else " ".join(raised.value.__notes__)
        assert "cleanup unresolved" in report and names["moved"] in report
        assert lifecycle["dropped"] is False and lifecycle["unresolved"]
        with engine.connect() as conn:
            for name in names.values():
                assert conn.execute(text("select count(*) from pg_database where datname = :n"),
                                    {"n": name}).scalar() == 1
    finally:
        _drop_all(engine, names.values())


def test_a_replacement_after_the_original_was_dropped_is_preserved(setup):
    url, *_, engine = setup
    swapped = None
    with pytest.raises(_Injected) as raised:
        with evaluator_database(url) as (eval_url, lifecycle):
            swapped = make_url(eval_url).database
            with _admin(engine) as conn:
                conn.execute(text(f'drop database "{swapped}" with (force)'))
                conn.execute(text(f'create database "{swapped}"'))
            raise _Injected("after the swap")
    try:
        assert lifecycle["dropped"] is False and lifecycle["absent_after_drop"] is True
        assert any("a different database now holds" in note for note in raised.value.__notes__)
        assert _evaluator_databases(engine) == [swapped]
    finally:
        _drop_all(engine, [swapped])


@pytest.mark.parametrize("variable", ["PGHOSTADDR", "PGHOST", "PGPORT", "PGDATABASE", "PGSERVICE", "PGOPTIONS"])
def test_routing_environment_is_refused_before_any_connection(setup, monkeypatch, variable):
    """Safety closure B, reproduced at a947559: PGHOSTADDR redirected the
    administrative connection, and the evaluator database was created on
    another server. Now the run refuses before connecting at all."""
    url, *_, engine = setup
    connections = []
    from sqlalchemy.engine import Engine

    original_connect = Engine.connect
    monkeypatch.setattr(Engine, "connect", lambda self, *a, **k: connections.append(self.url) or
                        original_connect(self, *a, **k))
    monkeypatch.setenv(variable, "127.0.0.2")
    with pytest.raises(EvaluationTargetError, match=variable):
        with evaluator_database(url):
            pytest.fail("connected despite a routing variable")
    monkeypatch.undo()
    assert connections == [] and _evaluator_databases(engine) == []


def test_a_connection_to_another_server_address_is_refused_before_creation(setup, monkeypatch):
    """Safety closure B: the administrative connection must report the
    acknowledged server address and port before anything is created."""
    import ipaddress

    from evaluation.inbox_eval import fresh_database

    url, *_, engine = setup
    monkeypatch.setattr(fresh_database, "expected_addresses", lambda _url: {ipaddress.ip_address("192.0.2.1")})
    with pytest.raises(EvaluationTargetError, match="different server address"):
        with evaluator_database(url):
            pytest.fail("accepted a different server address")
    assert _evaluator_databases(engine) == []


def test_a_database_differing_only_by_case_is_not_acknowledged(setup, monkeypatch):
    """Safety closure C, reproduced at a947559: with the optional QA guard
    off, a URL naming the upper-case variant of the acknowledged database was
    accepted. PostgreSQL treats them as distinct databases."""
    url, taxonomy, dataset, context, engine = setup
    other = make_url(url).database.upper()
    with _admin(engine) as conn:
        conn.execute(text(f'create database "{other}"'))
    try:
        monkeypatch.delenv("CALITRANS_ALLOW_QA_DATA", raising=False)
        monkeypatch.delenv("CALITRANS_QA_DATABASE_IDENTITY", raising=False)
        variant = make_url(url).set(database=other).render_as_string(hide_password=False)
        with pytest.raises(EvaluationTargetError, match="case-sensitive"):
            conditions.run_database(dataset, taxonomy, context, variant, scenarios=("unique",))
        assert _evaluator_databases(engine) == []
    finally:
        _drop_all(engine, [other])


def test_context_evaluation_reproduces_committed_results_with_verified_cleanup(setup, capsys):
    """Full --check; other suites' records in the acknowledged database no
    longer matter, because the evaluator never uses it."""
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import evaluate_inbox_context

    assert evaluate_inbox_context.main(["--check"]) == 0 or pytest.fail(capsys.readouterr().err)
