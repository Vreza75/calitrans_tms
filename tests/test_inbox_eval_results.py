"""EI-EVAL-01A: the committed baseline is reproducible from the code and dataset."""
import json


def test_committed_results_are_reproducible():
    """Re-running the evaluation reproduces the committed results exactly
    (everything but the code revision). A rule change that moves any number
    fails here until results.json is regenerated and reviewed."""
    from evaluation.inbox_eval import report
    from evaluation.inbox_eval.dataset import REPO_ROOT, load_dataset, load_taxonomy

    taxonomy = load_taxonomy(REPO_ROOT / "evaluation/taxonomy/inbox_v1.json")
    dataset = load_dataset(REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1.manifest.json", taxonomy)
    output = "evaluation/results/inbox_synthetic_v1/"
    first = report.evaluate(dataset, taxonomy, output_dir_relative=output)
    second = report.evaluate(dataset, taxonomy, output_dir_relative=output)
    assert report.to_json(first) == report.to_json(second)
    committed = json.loads((REPO_ROOT / output / "results.json").read_text(encoding="utf-8"))
    assert report.comparable(committed) == report.comparable(first)
    assert first["pipeline"]["blocked_access_attempts"]["network"] == 0


def test_committed_markdown_is_the_rendering_of_the_committed_results():
    """results.md must be exactly what the renderer produces from the results
    at the recorded code revision: no stale or hand-edited summary."""
    from evaluation.inbox_eval import report
    from evaluation.inbox_eval.dataset import REPO_ROOT

    output = REPO_ROOT / "evaluation/results/inbox_synthetic_v1"
    committed = json.loads((output / "results.json").read_text(encoding="utf-8"))
    assert (output / "results.md").read_text(encoding="utf-8") == report.to_markdown(committed)


def test_check_mode_rejects_a_stale_markdown_summary(tmp_path):
    import shutil
    import sys

    from evaluation.inbox_eval.dataset import REPO_ROOT

    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import evaluate_inbox

    out = REPO_ROOT / "evaluation/results/.check-test"
    try:
        shutil.copytree(REPO_ROOT / "evaluation/results/inbox_synthetic_v1", out)
        assert evaluate_inbox.main(["--check", "--output", str(out)]) == 0
        (out / "results.md").write_text((out / "results.md").read_text(encoding="utf-8") + "edited\n",
                                        encoding="utf-8")
        assert evaluate_inbox.main(["--check", "--output", str(out)]) == 1
    finally:
        shutil.rmtree(out, ignore_errors=True)
