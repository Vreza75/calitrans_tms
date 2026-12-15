"""EI-EVAL-01B on a disposable PostgreSQL database. Skipped unless
INBOX_CERTIFICATION_DATABASE_URL points at an acknowledged scratch database
(see harness.require_scratch_database_url)."""
import os
import sys

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from evaluation.inbox_eval import conditions
from evaluation.inbox_eval.context import load_context
from evaluation.inbox_eval.dataset import REPO_ROOT, load_dataset, load_taxonomy

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires INBOX_CERTIFICATION_DATABASE_URL pointing at a disposable, acknowledged scratch database.",
)

SENTINEL_CUSTOMER = "EI-EVAL-01B Sentinel Customer"
SENTINEL_LOAD_ID = 777001


@pytest.fixture(scope="module")
def setup():
    from tests.integration.operations_inbox.harness import require_scratch_database_url, reset_scratch_schema

    url = require_scratch_database_url()
    reset_scratch_schema(url)  # idempotent; the sentinels below need the tables
    taxonomy = load_taxonomy(REPO_ROOT / "evaluation/taxonomy/inbox_v1.json")
    dataset = load_dataset(REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1.manifest.json", taxonomy)
    context = load_context(REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1_context.manifest.json", dataset)
    engine = create_engine(url, poolclass=NullPool, future=True)
    yield url, taxonomy, dataset, context, engine
    engine.dispose()


def _fingerprint(engine):
    with engine.connect() as conn:
        return conditions._fingerprint(conn)


def _database_name(url):
    from sqlalchemy.engine import make_url

    return make_url(url).database


def test_foreign_records_are_refused_before_any_write(setup):
    """P2-01: a load and a customer the evaluator did not create make it
    refuse before migrations or seeding; every table is unchanged."""
    url, taxonomy, dataset, context, engine = setup
    with engine.begin() as conn:
        conn.execute(text("insert into customers (company_name) values (:n)"), {"n": SENTINEL_CUSTOMER})
        conn.execute(text("insert into loads (id, load_id, booking_number, customer, status) "
                          "values (:id, 'OPERATOR-777001', 'SENT0777001', :n, 'New')"),
                     {"id": SENTINEL_LOAD_ID, "n": SENTINEL_CUSTOMER})
    try:
        before = _fingerprint(engine)
        with pytest.raises(conditions.ForeignDataError) as refused:
            conditions.run_database(dataset, taxonomy, context, url, scenarios=("unique",))
        assert {"customers", "loads"} <= set(refused.value.foreign)
        assert _fingerprint(engine) == before
    finally:  # remove only this test's own sentinel rows
        with engine.begin() as conn:
            conn.execute(text("delete from loads where id = :id and load_id = 'OPERATOR-777001'"),
                         {"id": SENTINEL_LOAD_ID})
            conn.execute(text("delete from customers where company_name = :n"), {"n": SENTINEL_CUSTOMER})


def test_a_preexisting_read_only_setting_is_refused_without_writes(setup):
    url, taxonomy, dataset, context, engine = setup
    name = _database_name(url)
    with engine.begin() as conn:
        conn.execute(text(f'alter database "{name}" set default_transaction_read_only = off'))
    try:
        before = _fingerprint(engine)
        with pytest.raises(conditions.ForeignDataError, match="default_transaction_read_only"):
            conditions.run_database(dataset, taxonomy, context, url, scenarios=("unique",))
        assert _fingerprint(engine) == before
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'alter database "{name}" reset default_transaction_read_only'))


def test_context_evaluation_reproduces_committed_results_with_verified_cleanup(setup, capsys):
    """Full --check on a database holding only evaluator-owned data. In a
    shared certification database other tests' records are present, so the
    evaluator would (correctly) refuse; run this against a fresh scratch
    database instead."""
    url, _, _, context, engine = setup
    with engine.connect() as conn:
        foreign = conditions.foreign_data(conn, context, _database_name(url))
    if foreign:
        pytest.skip(f"scratch database holds records from other tests ({sorted(foreign)}); "
                    "run this test alone against a fresh scratch database")
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import evaluate_inbox_context

    assert evaluate_inbox_context.main(["--check"]) == 0
    assert "OK    results.json and results.md match a fresh run" in capsys.readouterr().out
