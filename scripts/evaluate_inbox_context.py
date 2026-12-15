"""EI-EVAL-01B: offline, controlled-match and database-aware evaluation.

Usage (from the repository root, with an acknowledged disposable database):

    INBOX_CERTIFICATION_DATABASE_URL=... INBOX_CERTIFICATION_DATABASE_IDENTITY=... \\
        python scripts/evaluate_inbox_context.py            # write results.json and results.md
    python scripts/evaluate_inbox_context.py --check        # exit 1 if either differs from a fresh run

The database URL must pass the certification harness's scratch-database gate
(tests/integration/operations_inbox/harness.py: a disposable/test marker in
the database name and a matching acknowledged identity). The acknowledged
database is never read or written: its connection only creates a fresh,
empty, uniquely named database on the same server (the role needs CREATEDB;
otherwise, if the name exists, if the acknowledged identity does not match
exactly (case-sensitive database name) or if a libpq routing variable such as
PGHOSTADDR is set, the run refuses with exit 2). The database is dropped only
when its recorded oid still holds its name; otherwise it is preserved and
the run exits 1. The run
applies the migrations there, seeds synthetic customers and loads per
message, keeps it read-only while the pipeline runs, fingerprints every table
before and after each message, and drops the whole database afterwards. No
network access and no other database is allowed; direct driver connections
with unrecognized or conflicting routing parameters are refused.
The PostgreSQL version is recorded as environment metadata and excluded from
the --check comparison. Execution time is printed only.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evaluation.inbox_eval import comparison, conditions  # noqa: E402
from evaluation.inbox_eval.context import load_context  # noqa: E402
from evaluation.inbox_eval.dataset import DatasetError, load_dataset, load_taxonomy  # noqa: E402
from evaluation.inbox_eval.fresh_database import CleanupUnresolvedError, EvaluationTargetError  # noqa: E402

DEFAULT_MANIFEST = REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1.manifest.json"
DEFAULT_CONTEXT = REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1_context.manifest.json"
DEFAULT_TAXONOMY = REPO_ROOT / "evaluation/taxonomy/inbox_v1.json"
DEFAULT_OUTPUT = REPO_ROOT / "evaluation/results/inbox_synthetic_v1_context"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--context", type=Path, default=DEFAULT_CONTEXT)
    parser.add_argument("--taxonomy", type=Path, default=DEFAULT_TAXONOMY)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true",
                        help="compare with the committed results.json and results.md instead of writing")
    args = parser.parse_args(argv)
    output = args.output.resolve()
    try:
        taxonomy = load_taxonomy(args.taxonomy.resolve())
        dataset = load_dataset(args.manifest.resolve(), taxonomy)
        context = load_context(args.context.resolve(), dataset)
    except DatasetError as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        return 2
    url = os.environ.get("INBOX_CERTIFICATION_DATABASE_URL")
    if not url:
        print("FAIL  INBOX_CERTIFICATION_DATABASE_URL is not set: the database-aware condition needs an "
              "acknowledged disposable PostgreSQL database", file=sys.stderr)
        return 2
    timings = {}
    started = time.monotonic()
    offline_rows, offline_attempts = conditions.run_offline(dataset, taxonomy, context)
    timings["offline"] = time.monotonic() - started
    started = time.monotonic()
    controlled_rows, controlled_attempts = conditions.run_controlled(dataset, taxonomy, context)
    timings["controlled"] = time.monotonic() - started
    started = time.monotonic()
    try:
        database_rows, audit = conditions.run_database(dataset, taxonomy, context, url)
    except CleanupUnresolvedError as exc:  # the run finished, but its database was preserved
        print(f"FAIL  {exc}", file=sys.stderr)
        return 1
    except EvaluationTargetError as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        for note in getattr(exc, "__notes__", ()):  # e.g. an unresolved cleanup after the refusal
            print(f"FAIL  {note}", file=sys.stderr)
        return 2
    timings["database (all scenarios, incl. migrations)"] = time.monotonic() - started
    runs = {"offline": offline_rows, "controlled": controlled_rows,
            **{f"database:{name}": rows for name, rows in database_rows.items()}}
    attempts = {"offline": dict(sorted(offline_attempts.items())),
                "controlled": dict(sorted(controlled_attempts.items())),
                **{f"database:{name}": a for name, a in audit.pop("blocked_access_attempts").items()}}
    environment = {"postgresql_major": audit.pop("postgresql_major")}
    report = comparison.build_report(dataset, taxonomy, context, runs, audit, attempts,
                                     output_dir_relative=str(output.relative_to(REPO_ROOT)) + "/",
                                     environment=environment)
    for name, seconds in timings.items():
        print(f"time  {name}: {seconds:.1f} s (measured)")
    if not audit["cleanup"]["verified"] or audit["mutations_detected"]:
        print("FAIL  database cleanup or mutation check failed", file=sys.stderr)
        return 1
    if args.check:
        committed = json.loads((output / "results.json").read_text(encoding="utf-8"))
        if comparison.comparable(committed) != comparison.comparable(report):
            print("FAIL  results differ from the committed results.json", file=sys.stderr)
            return 1
        expected_md = comparison.to_markdown(comparison.with_metadata_of(report, committed))
        if (output / "results.md").read_text(encoding="utf-8") != expected_md:
            print("FAIL  results.md does not match the rendering of results.json", file=sys.stderr)
            return 1
        print("OK    results.json and results.md match a fresh run")
        return 0
    output.mkdir(parents=True, exist_ok=True)
    (output / "results.json").write_text(comparison.to_json(report), encoding="utf-8")
    (output / "results.md").write_text(comparison.to_markdown(report), encoding="utf-8")
    for name in comparison.HEADLINE:
        m = report["conditions"][name]
        print(f"{name:16} intent {m['intent_accuracy']:.4f}  macro F1 {m['intent_macro_f1']:.4f}  "
              f"routing {m['routing_accuracy']:.4f}  links {m['load_link']['correct']}/{m['load_link']['links']}")
    print(f"wrote {output.relative_to(REPO_ROOT)}/results.json and results.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
