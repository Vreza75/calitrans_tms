"""EI-EVAL-01A: offline classification and routing evaluation.

Usage (from the repository root):

    python scripts/evaluate_inbox.py            # write results.json and results.md
    python scripts/evaluate_inbox.py --check    # recompute; exit 1 if results.json or results.md differ

Runs the current Operations Inbox pipeline over a labelled dataset with every
network and database connection blocked. Importing the application may load
its local configuration, but no credential is used: every connection is refused
and model-provider keys are hidden. Writes only the two result files. Exit 2 means the taxonomy, manifest or dataset is invalid.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evaluation.inbox_eval import report as report_module  # noqa: E402
from evaluation.inbox_eval.dataset import DatasetError, load_dataset, load_taxonomy  # noqa: E402

DEFAULT_MANIFEST = REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1.manifest.json"
DEFAULT_TAXONOMY = REPO_ROOT / "evaluation/taxonomy/inbox_v1.json"
DEFAULT_OUTPUT = REPO_ROOT / "evaluation/results/inbox_synthetic_v1"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--taxonomy", type=Path, default=DEFAULT_TAXONOMY)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true",
                        help="compare with the committed results.json instead of writing")
    args = parser.parse_args(argv)
    output = args.output.resolve()
    try:
        taxonomy = load_taxonomy(args.taxonomy.resolve())
        dataset = load_dataset(args.manifest.resolve(), taxonomy)
    except DatasetError as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        return 2
    result = report_module.evaluate(dataset, taxonomy,
                                    output_dir_relative=str(output.relative_to(REPO_ROOT)) + "/")
    if args.check:
        committed_path = output / "results.json"
        if not committed_path.exists():
            print(f"FAIL  {committed_path} does not exist", file=sys.stderr)
            return 1
        committed = json.loads(committed_path.read_text(encoding="utf-8"))
        if report_module.comparable(committed) != report_module.comparable(result):
            print("FAIL  results differ from the committed results.json; re-run without --check "
                  "and review the change", file=sys.stderr)
            return 1
        # The Markdown is rendered from these results at the recorded code
        # revision, so a stale or hand-edited results.md is caught too.
        markdown_path = output / "results.md"
        expected_markdown = report_module.to_markdown({**result, "code_revision": committed["code_revision"]})
        if not markdown_path.exists() or markdown_path.read_text(encoding="utf-8") != expected_markdown:
            print("FAIL  results.md does not match the rendering of results.json; re-render it and review "
                  "the change", file=sys.stderr)
            return 1
        print("OK    results.json and results.md match a fresh run")
        return 0
    output.mkdir(parents=True, exist_ok=True)
    (output / "results.json").write_text(report_module.to_json(result), encoding="utf-8")
    (output / "results.md").write_text(report_module.to_markdown(result), encoding="utf-8")
    r = result["results"]
    print(f"intent accuracy {r['intent']['accuracy']:.4f}  macro F1 {r['intent']['macro_f1']:.4f}  "
          f"routing {r['routing']['accuracy']:.4f}  critical recall {r['critical']['recall']:.4f}  "
          f"false archive {r['false_archive']['rate']:.4f}")
    print(f"wrote {output.relative_to(REPO_ROOT)}/results.json and results.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
