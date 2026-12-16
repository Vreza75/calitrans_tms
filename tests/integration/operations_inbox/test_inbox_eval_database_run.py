"""EI-EVAL-01B database condition, end to end, in a runner-provisioned database.

Run through the certified runner, which gives this module its own fresh
database and tears it down (see evaluation/README.md):

    bash scripts/certify_expanded_suite.sh \\
        --only tests/integration/operations_inbox/test_inbox_eval_database_run.py

With EI_EVAL_CONTEXT_WRITE_RESULTS=1 the run writes results.json and
results.md instead of checking them. Outside a fresh database the test
skips; the runner counts a partition without an executed test as failed."""
import os
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from evaluation.inbox_eval import conditions
from evaluation.inbox_eval.context import load_context
from evaluation.inbox_eval.database_target import EvaluationTargetError, require_fresh
from evaluation.inbox_eval.dataset import REPO_ROOT, load_dataset, load_taxonomy

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires INBOX_CERTIFICATION_DATABASE_URL pointing at a fresh, runner-provisioned database.",
)


def test_context_evaluation_in_a_fresh_runner_database(capsys):
    from tests.integration.operations_inbox.harness import require_scratch_database_url

    url = require_scratch_database_url()
    engine = create_engine(url, poolclass=NullPool, future=True)
    try:
        with engine.connect() as conn:
            require_fresh(conn)
    except EvaluationTargetError as refused:
        pytest.skip(f"not a fresh runner-provisioned database: {refused}")
    finally:
        engine.dispose()

    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import evaluate_inbox_context

    write = os.environ.get("EI_EVAL_CONTEXT_WRITE_RESULTS") == "1"
    code = evaluate_inbox_context.main([] if write else ["--check"])
    assert code == 0, capsys.readouterr().err

    # The database is now used: a second run refuses it before writing.
    taxonomy = load_taxonomy(REPO_ROOT / "evaluation/taxonomy/inbox_v1.json")
    dataset = load_dataset(REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1.manifest.json", taxonomy)
    context = load_context(REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1_context.manifest.json", dataset)
    with pytest.raises(EvaluationTargetError, match="not fresh"):
        conditions.run_database(dataset, taxonomy, context, url, scenarios=("unique",))
