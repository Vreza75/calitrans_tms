"""EI-EVAL-01B: seed context, scenario seeding and the database-scoped guard."""
import json
import socket

import pytest

from evaluation.inbox_eval.context import (
    SCENARIOS,
    expected_load_id,
    load_context,
    scenario_rows,
)
from evaluation.inbox_eval.dataset import REPO_ROOT, DatasetError, load_dataset, load_taxonomy
from evaluation.inbox_eval.offline import OfflineAccessBlocked, database_only

CONTEXT = REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1_context.manifest.json"


@pytest.fixture(scope="module")
def setup():
    taxonomy = load_taxonomy(REPO_ROOT / "evaluation/taxonomy/inbox_v1.json")
    dataset = load_dataset(REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1.manifest.json", taxonomy)
    return taxonomy, dataset, load_context(CONTEXT, dataset)


def test_context_is_pinned_and_covers_every_message(setup):
    _, dataset, context = setup
    assert sorted(context.data["messages"]) == [item["id"] for item in dataset.items]
    referring = [i for i, m in context.data["messages"].items() if m["expected_load"] is not None]
    assert len(referring) == 33


def test_a_changed_context_file_is_rejected(tmp_path, setup):
    _, dataset, _ = setup
    manifest = json.loads(CONTEXT.read_text(encoding="utf-8"))
    data = (CONTEXT.parent / manifest["data_file"]).read_text(encoding="utf-8")
    (tmp_path / manifest["data_file"]).write_text(data.replace("HOU8847201", "HOU8847209", 1), encoding="utf-8")
    (tmp_path / "m.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(DatasetError, match="SHA-256"):
        load_context(tmp_path / "m.json", dataset)


def test_scenarios_seed_the_documented_rows(setup):
    _, _, context = setup
    unique = scenario_rows(context, "booking_update-en", "unique")
    assert unique == [{"id": 1001, "booking_number": "HOU8847201", "container_number": "TGHU4827361",
                       "reference_number": "HOU8847201", "customer": "Brazos Valley Furniture"}]
    assert [r["id"] for r in scenario_rows(context, "booking_update-en", "ambiguous")] == [1001, 1002]
    assert scenario_rows(context, "booking_update-en", "conflicting")[0]["customer"] == "Harbor Point Distributors"
    assert scenario_rows(context, "booking_update-en", "unmatched") == []
    assert scenario_rows(context, "booking_update-en", "unique_no_reference")[0]["reference_number"] is None
    assert [expected_load_id(context, "booking_update-en", s) for s in SCENARIOS] == [1001, None, None, None, 1001]
    assert all(expected_load_id(context, "spam-en", s) is None for s in SCENARIOS)


def test_database_guard_allows_only_the_disposable_target():
    import db_client
    from sqlalchemy import create_engine

    allowed = "postgresql://u:p@127.0.0.1:55432/calitrans_disposable_x"
    attempts = {}
    with database_only(attempts, allowed):
        with pytest.raises(OfflineAccessBlocked):
            db_client.get_engine("postgresql://u:p@db.example.com:5432/calitrans")
        with pytest.raises(OfflineAccessBlocked):
            create_engine("postgresql://u:p@127.0.0.1:55432/other_database").connect()
        with pytest.raises(OfflineAccessBlocked):
            socket.create_connection(("example.com", 443))
    assert attempts["database"] == 2 and attempts["network"] == 1 and attempts["database_allowed"] == 0


@pytest.mark.parametrize("connect", [
    lambda psycopg2: psycopg2.connect(host="127.0.0.1", port=1, dbname="production_db", user="u", password="p"),
    lambda psycopg2: psycopg2.connect("host=db.example.com port=5432 dbname=calitrans user=u"),
    lambda psycopg2: psycopg2.connect(host="127.0.0.1", port=55432, dbname="other_database", user="u"),
])
def test_database_guard_refuses_direct_driver_connections_elsewhere(connect):
    """P2-01: a direct psycopg connection that bypasses SQLAlchemy and
    db_client is refused and counted, without reaching the driver."""
    import psycopg2

    attempts = {}
    with database_only(attempts, "postgresql://u:p@127.0.0.1:55432/calitrans_disposable_x"):
        with pytest.raises(OfflineAccessBlocked):
            connect(psycopg2)
    assert attempts["database"] == 1 and attempts["driver_allowed"] == 0


def test_result_equivalence_ignores_environment_but_not_results():
    """P2-02: the same business results compare equal whatever PostgreSQL
    version produced them; a changed prediction still fails."""
    import copy

    from evaluation.inbox_eval import comparison

    report = {"code_revision": {"git_sha": "a"}, "environment": {"postgresql_major": 16},
              "items": [{"id": "x", "predictions": {"offline": {"intent": "invoice"}}}]}
    other = copy.deepcopy(report)
    other["environment"]["postgresql_major"] = 17
    other["code_revision"]["git_sha"] = "b"
    assert comparison.comparable(report) == comparison.comparable(other)
    other["items"][0]["predictions"]["offline"]["intent"] = "spam"
    assert comparison.comparable(report) != comparison.comparable(other)


ALLOWED = "postgresql://u:p@127.0.0.1:55432/calitrans_disposable_x"


@pytest.mark.parametrize("connect", [
    # Final P2-01 finding B: a conflicting hostaddr routes libpq elsewhere.
    lambda pg: pg.connect(host="127.0.0.1", hostaddr="10.255.255.1", port=55432,
                          dbname="calitrans_disposable_x", user="u", connect_timeout=1),
    lambda pg: pg.connect("host=127.0.0.1 hostaddr=10.255.255.1 port=55432 dbname=calitrans_disposable_x user=u"),
    lambda pg: pg.connect("postgresql://u@127.0.0.1:55432/calitrans_disposable_x?hostaddr=10.255.255.1"),
    lambda pg: pg.connect("host=127.0.0.1 port=55432 dbname=calitrans_disposable_x user=u", hostaddr="10.255.255.1"),
    lambda pg: pg.connect(host="127.0.0.1", hostaddr="localhost", port=55432, dbname="calitrans_disposable_x"),
    # Other routing parameters and DSN variations.
    lambda pg: pg.connect(host="127.0.0.1", port=55432, dbname="calitrans_disposable_x", service="prod"),
    lambda pg: pg.connect("service=prod host=127.0.0.1 port=55432 dbname=calitrans_disposable_x"),
    lambda pg: pg.connect("host=127.0.0.1,db.example.com port=55432,5432 dbname=calitrans_disposable_x"),
    lambda pg: pg.connect("postgresql://u@127.0.0.1:55432,db.example.com:5432/calitrans_disposable_x"),
    lambda pg: pg.connect("host=127.0.0.1 port=55432 dbname=calitrans_disposable_x target_session_attrs=any"),
    lambda pg: pg.connect("host=127.0.0.1 port=55432 dbname=calitrans_disposable_x", host="db.example.com"),
    lambda pg: pg.connect("host=127.0.0.1 port=55432 dbname=calitrans_disposable_x", dbname="production"),
    lambda pg: pg.connect(host="127.0.0.1", port=55432, dbname="calitrans_disposable_x", database="production"),
    lambda pg: pg.connect("this is not a dsn"),
    lambda pg: pg.connect(b"host=127.0.0.1 port=55432 dbname=calitrans_disposable_x"),
    # Missing parameters would fall back to libpq defaults and environment.
    lambda pg: pg.connect("dbname=calitrans_disposable_x"),
    lambda pg: pg.connect(host="127.0.0.1", dbname="calitrans_disposable_x"),
    lambda pg: pg.connect(""),
])
def test_database_guard_refuses_conflicting_or_unrecognized_routing(connect):
    import psycopg2

    attempts = {}
    with database_only(attempts, ALLOWED):
        with pytest.raises(OfflineAccessBlocked):
            connect(psycopg2)
    assert attempts["database"] == 1 and attempts["driver_allowed"] == 0


def test_database_guard_refuses_sqlalchemy_routing_overrides():
    """URL query parameters and connect_args reach the driver gate."""
    from sqlalchemy import create_engine

    attempts = {}
    with database_only(attempts, ALLOWED):
        with pytest.raises(OfflineAccessBlocked):
            create_engine(ALLOWED + "?hostaddr=10.255.255.1").connect()
        with pytest.raises(OfflineAccessBlocked):
            create_engine(ALLOWED, connect_args={"hostaddr": "10.255.255.1"}).connect()
        with pytest.raises(OfflineAccessBlocked):
            create_engine(ALLOWED + "?service=prod").connect()
    assert attempts["database"] == 3 and attempts["driver_allowed"] == 0


@pytest.mark.parametrize("variable", ["PGHOSTADDR", "PGSERVICE", "PGHOST", "PGPORT", "PGDATABASE", "PGSERVICEFILE"])
def test_database_guard_removes_and_refuses_routing_environment(monkeypatch, variable):
    import os

    import psycopg2

    monkeypatch.setenv(variable, "10.255.255.1")
    attempts = {}
    with database_only(attempts, ALLOWED):
        assert variable not in os.environ  # libpq cannot read it during the run
        os.environ[variable] = "10.255.255.1"  # set again by code under evaluation
        try:
            with pytest.raises(OfflineAccessBlocked):
                psycopg2.connect(host="127.0.0.1", port=55432, dbname="calitrans_disposable_x", user="u")
        finally:
            del os.environ[variable]
    assert os.environ[variable] == "10.255.255.1"  # restored afterwards
    assert attempts["database"] == 1


@pytest.mark.parametrize("args,kwargs", [
    ((), {"host": "127.0.0.1", "port": 55432, "dbname": "calitrans_disposable_x", "user": "u", "password": "p"}),
    (("host=127.0.0.1 port=55432 dbname=calitrans_disposable_x user=u",), {}),
    (("postgresql://u:p@127.0.0.1:55432/calitrans_disposable_x?connect_timeout=5",), {}),
    # db_client.get_engine pins hostaddr to the validated loopback host itself.
    ((), {"host": "127.0.0.1", "hostaddr": "127.0.0.1", "port": "55432", "database": "calitrans_disposable_x"}),
    (("host=127.0.0.1 port=55432 dbname=calitrans_disposable_x",), {"hostaddr": "127.0.0.1", "sslmode": "disable"}),
])
def test_driver_target_accepts_only_the_exact_allowed_target(args, kwargs):
    from evaluation.inbox_eval.offline import _identity, driver_target

    assert driver_target(args, kwargs, "127.0.0.1") == _identity("127.0.0.1", 55432, "calitrans_disposable_x")


CASE_VARIANT = "CALITRANS_DISPOSABLE_X"


@pytest.mark.parametrize("connect", [
    lambda pg: pg.connect(host="127.0.0.1", port=55432, dbname=CASE_VARIANT, user="u"),
    lambda pg: pg.connect(f"postgresql://u@127.0.0.1:55432/{CASE_VARIANT}"),
    lambda pg: pg.connect(f"host=127.0.0.1 port=55432 dbname={CASE_VARIANT} user=u"),
])
def test_database_guard_treats_database_names_case_sensitively(connect):
    """Boundary review B: PostgreSQL database names are case-sensitive, so a
    database differing only by case is another database and is refused."""
    import psycopg2

    attempts = {}
    with database_only(attempts, ALLOWED):
        with pytest.raises(OfflineAccessBlocked):
            connect(psycopg2)
    assert attempts["database"] == 1 and attempts["driver_allowed"] == 0


def test_sqlalchemy_gate_treats_database_names_case_sensitively():
    from sqlalchemy import create_engine

    attempts = {}
    with database_only(attempts, ALLOWED):
        with pytest.raises(OfflineAccessBlocked):
            create_engine(f"postgresql://u:p@127.0.0.1:55432/{CASE_VARIANT}").connect()
    assert attempts["database"] == 1


@pytest.mark.parametrize("query", [
    "dbname=other", "database=other", "host=10.0.0.1", "hostaddr=10.0.0.1", "port=5432",
    "service=prod", "options=-c%20search_path%3Dother", "target_session_attrs=any",
    "sslmode=disable&sslmode=require",
])
def test_sanitized_connection_refuses_routing_parameters(query):
    """Boundary review A: a connection option must never redirect the
    evaluator's connections; it is refused rather than merged."""
    from evaluation.inbox_eval.database_target import EvaluationTargetError, sanitized_connection

    with pytest.raises(EvaluationTargetError):
        sanitized_connection(f"{ALLOWED}?{query}")


@pytest.mark.parametrize("url", [
    "mysql://u:p@127.0.0.1:3306/calitrans_disposable_x",
    "postgresql://u:p@127.0.0.1/calitrans_disposable_x",
    "postgresql://u:p@127.0.0.1:55432/",
])
def test_sanitized_connection_requires_an_explicit_postgresql_target(url):
    from evaluation.inbox_eval.database_target import EvaluationTargetError, sanitized_connection

    with pytest.raises(EvaluationTargetError):
        sanitized_connection(url)


def test_sanitized_connection_keeps_only_allowed_parameters_and_case():
    from evaluation.inbox_eval.database_target import sanitized_connection

    url = sanitized_connection("postgresql://u:p@127.0.0.1:55432/Calitrans_Disposable_X?sslmode=disable")
    assert (url.host, url.port, url.database, dict(url.query)) == (
        "127.0.0.1", 55432, "Calitrans_Disposable_X", {"sslmode": "disable"})
    assert url.set(database="calitrans_ineval_disposable_ab").database == "calitrans_ineval_disposable_ab"


@pytest.mark.parametrize("acknowledged,url,accepted", [
    ("127.0.0.1:55432/calitrans_disposable_x", "postgresql://u@127.0.0.1:55432/calitrans_disposable_x", True),
    ("LOCALHOST:55432/calitrans_disposable_x", "postgresql://u@localhost:55432/calitrans_disposable_x", True),
    ("127.0.0.1:55432/calitrans_disposable_x", "postgresql://u@127.0.0.1:55432/CALITRANS_DISPOSABLE_X", False),
    ("127.0.0.1:55432/Calitrans_Disposable_X", "postgresql://u@127.0.0.1:55432/calitrans_disposable_x", False),
    ("127.0.0.1:55432/calitrans_disposable_x", "postgresql://u@127.0.0.1:55433/calitrans_disposable_x", False),
])
def test_acknowledgement_is_exact_and_case_sensitive_for_database_names(monkeypatch, acknowledged, url, accepted):
    from sqlalchemy.engine import make_url

    from evaluation.inbox_eval.database_target import EvaluationTargetError, require_exact_acknowledgement

    monkeypatch.setenv("INBOX_CERTIFICATION_DATABASE_IDENTITY", acknowledged)
    if accepted:
        require_exact_acknowledgement(make_url(url))
    else:
        with pytest.raises(EvaluationTargetError, match="case-sensitive"):
            require_exact_acknowledgement(make_url(url))


@pytest.mark.parametrize("variable", ["PGHOSTADDR", "PGHOST", "PGPORT", "PGDATABASE", "PGSERVICE",
                                      "PGSERVICEFILE", "PGSYSCONFDIR", "PGOPTIONS", "PGTARGETSESSIONATTRS"])
def test_routing_environment_is_refused_by_name(monkeypatch, variable):
    from evaluation.inbox_eval.database_target import ROUTING_ENV, EvaluationTargetError, require_no_routing_environment

    for name in ROUTING_ENV:
        monkeypatch.delenv(name, raising=False)
    require_no_routing_environment()
    monkeypatch.setenv(variable, "10.255.255.1")
    with pytest.raises(EvaluationTargetError, match=variable):
        require_no_routing_environment()


AUTHORIZED_DB = "calitrans_disposable_ab12_0"
NONCE = "0123456789abcdef" * 4


@pytest.mark.parametrize("value,accepted", [
    (f"{AUTHORIZED_DB}:{NONCE}", True),
    ("", False), ("1", False), ("true", False), (AUTHORIZED_DB, False),
    (f"{AUTHORIZED_DB}:{NONCE[:-1]}", False), (f"{AUTHORIZED_DB}:{NONCE.upper()}", False),
    (f"{AUTHORIZED_DB}:{NONCE} ", False), (f"other_db:{NONCE}", False),
    (f"{AUTHORIZED_DB.upper()}:{NONCE}", False),
])
def test_runner_authorization_is_run_scoped_and_names_the_database_exactly(monkeypatch, value, accepted):
    from sqlalchemy.engine import make_url

    from evaluation.inbox_eval.database_target import (RUNNER_AUTHORIZATION_ENV, EvaluationTargetError,
                                                       require_runner_authorization)

    monkeypatch.setenv(RUNNER_AUTHORIZATION_ENV, value)
    url = make_url(f"postgresql://u@127.0.0.1:55432/{AUTHORIZED_DB}")
    if accepted:
        assert require_runner_authorization(url) == value
    else:
        with pytest.raises(EvaluationTargetError, match="not authorized"):
            require_runner_authorization(url)


def test_evaluator_and_runner_agree_on_the_authorization_contract():
    import importlib.util

    from evaluation.inbox_eval import database_target
    from evaluation.inbox_eval.dataset import REPO_ROOT

    spec = importlib.util.spec_from_file_location("certify_partitioned", REPO_ROOT / "scripts/certify_partitioned.py")
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    assert runner.PARTITION_AUTHORIZATION == database_target.RUNNER_AUTHORIZATION_ENV
    assert runner.PARTITION_LABEL_PREFIX == database_target.RUNNER_LABEL_PREFIX
    assert runner.PARTITION_AUTHORIZATION in runner.CERTIFICATION_VARIABLES  # inherited values are stripped
    authorization = f"{AUTHORIZED_DB}:{NONCE}"
    assert runner.partition_label(authorization) == database_target.RUNNER_LABEL_PREFIX + __import__(
        "hashlib").sha256(authorization.encode()).hexdigest()
