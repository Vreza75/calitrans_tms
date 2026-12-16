"""EI-EVAL-01B: the committed results are reproducible without a database for
the offline and controlled conditions, and record a clean database run."""
import json

import pytest

from evaluation.inbox_eval import comparison, conditions
from evaluation.inbox_eval.context import SCENARIOS, load_context
from evaluation.inbox_eval.dataset import REPO_ROOT, load_dataset, load_taxonomy

RESULTS = REPO_ROOT / "evaluation/results/inbox_synthetic_v1_context/results.json"


@pytest.fixture(scope="module")
def setup():
    taxonomy = load_taxonomy(REPO_ROOT / "evaluation/taxonomy/inbox_v1.json")
    dataset = load_dataset(REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1.manifest.json", taxonomy)
    return taxonomy, dataset, load_context(
        REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1_context.manifest.json", dataset)


def test_offline_and_controlled_conditions_reproduce_the_committed_results(setup):
    """Recomputes the two conditions that need no database and compares them
    with the committed EI-EVAL-01B results (metrics and every item)."""
    taxonomy, dataset, context = setup
    committed = json.loads(RESULTS.read_text(encoding="utf-8"))
    offline_rows, _ = conditions.run_offline(dataset, taxonomy, context)
    controlled_rows, _ = conditions.run_controlled(dataset, taxonomy, context)
    for name, rows in (("offline", offline_rows), ("controlled", controlled_rows)):
        metrics = comparison._round(comparison.condition_metrics(rows, taxonomy, context))
        assert metrics == committed["conditions"][name], name
        ours = {r["id"]: comparison._round(comparison._compact(r)) for r in rows}
        assert ours == {i["id"]: i["predictions"][name] for i in committed["items"]}, name
    assert comparison.baseline_check(offline_rows)["offline_condition_reproduces_baseline"] is True
    assert committed["baseline"]["offline_condition_reproduces_baseline"] is True


def test_committed_report_records_a_clean_database_run():
    committed = json.loads(RESULTS.read_text(encoding="utf-8"))
    db = committed["database"]
    assert committed["environment"]["postgresql_major"] in (16, 17)
    assert "server_major" not in db and "postgresql_major" not in db
    assert db["mutations_detected"] == 0 and db["read_only_rejections"] == 0
    # Evaluator evidence; database teardown is the certified runner's, not recorded here.
    assert db["target"] == {"fresh_before_migrations": True, "read_only_setting_reset": True}
    assert db["teardown"].startswith("certified runner") and "cleanup" not in db
    assert db["messages_checked"] == 71 * len(SCENARIOS)
    assert all(a.get("network", 0) == 0 and a.get("database", 0) == 0
               for name, a in committed["pipeline"]["access_attempts"].items() if name.startswith("database:"))
    assert committed["code_revision"]["worktree_dirty"] is False


def test_committed_markdown_is_the_rendering_of_the_committed_results():
    committed = json.loads(RESULTS.read_text(encoding="utf-8"))
    assert (RESULTS.parent / "results.md").read_text(encoding="utf-8") == comparison.to_markdown(committed)
