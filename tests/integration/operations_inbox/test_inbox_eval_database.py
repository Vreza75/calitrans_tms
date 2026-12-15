"""EI-EVAL-01B: the full context-aware evaluation, including the database-aware
condition, reproduces the committed results on a disposable PostgreSQL
database. Skipped unless INBOX_CERTIFICATION_DATABASE_URL points at an
acknowledged scratch database (see harness.require_scratch_database_url)."""
import os
import sys

import pytest

from evaluation.inbox_eval.dataset import REPO_ROOT

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires INBOX_CERTIFICATION_DATABASE_URL pointing at a disposable, acknowledged scratch database.",
)


def test_context_evaluation_reproduces_committed_results_with_verified_cleanup(capsys):
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import evaluate_inbox_context

    assert evaluate_inbox_context.main(["--check"]) == 0
    assert "OK    results.json and results.md match a fresh run" in capsys.readouterr().out
