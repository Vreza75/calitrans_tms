"""EI-EVAL-01B database condition, end to end, in a runner-provisioned database.

Run through the certified runner, which gives this module its own fresh
database and tears it down (see evaluation/README.md):

    bash scripts/certify_expanded_suite.sh \\
        --only tests/integration/operations_inbox/test_inbox_eval_database_run.py

With EI_EVAL_CONTEXT_WRITE_RESULTS=1 the run writes results.json and
results.md instead of checking them. The target is validated, runner
authorization included, before any engine exists; without the runner's
authorization the test skips (the runner counts a partition without an
executed test as failed). An authorized database that is not labelled or
not fresh fails."""
import os
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

from evaluation.inbox_eval import conditions
from evaluation.inbox_eval.context import load_context
from evaluation.inbox_eval.database_target import (EvaluationTargetError, require_authorized_fresh_target,
                                                   validated_target)
from evaluation.inbox_eval.dataset import REPO_ROOT, load_dataset, load_taxonomy

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires INBOX_CERTIFICATION_DATABASE_URL pointing at a fresh, runner-provisioned database.",
)


def test_context_evaluation_in_a_fresh_runner_database(capsys, monkeypatch):
    connected = []
    original_connect = Engine.connect
    monkeypatch.setattr(Engine, "connect", lambda self, *a, **k: connected.append(self.url) or
                        original_connect(self, *a, **k))
    try:  # every check that needs no connection, before any engine exists
        target, authorization = validated_target(os.environ["INBOX_CERTIFICATION_DATABASE_URL"])
    except EvaluationTargetError as refused:
        assert connected == []
        pytest.skip(f"not a runner-provisioned database for this run: {refused}")
    assert connected == []
    monkeypatch.undo()
    url = target.render_as_string(hide_password=False)
    engine = create_engine(target, poolclass=NullPool, future=True)
    try:
        with engine.connect() as conn:  # read-only; a failure here fails the test
            require_authorized_fresh_target(conn, target.database, authorization)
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
