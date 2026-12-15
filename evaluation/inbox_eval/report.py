"""Assemble and render the EI-EVAL-01A evaluation report.

The JSON report is deterministic for a given dataset, taxonomy and code
revision: no timestamps, sorted keys, floats rounded to 4 places.
"""
from __future__ import annotations

import json
import subprocess

from evaluation.inbox_eval import metrics
from evaluation.inbox_eval.adapter import ENTRYPOINT, predict
from evaluation.inbox_eval.dataset import REPO_ROOT, LANGUAGES, Dataset, Taxonomy
from evaluation.inbox_eval.offline import offline

# Intents that concern a load Calitrans already has. How many of these the
# pipeline calls New Booking is reported as an observation; the report does
# not attribute a cause (see the dataset's analysis document).
EXISTING_LOAD_INTENTS = ("booking_update", "appointment_change", "cancellation", "status_request",
                         "document_request", "driver_issue", "port_issue", "missing_information")

CONVENTIONS = [
    "Synthetic data only: these numbers describe the pipeline on invented messages written to the labelling guide. They are not operational accuracy on real email.",
    "Intent: the pipeline's final request type for the first record of the message, mapped to taxonomy v1 through each intent's pipeline_type. Billing maps to invoice.",
    "Department: the pipeline's department_lane mapped through pipeline_department_map. Human Review means the message is routed to review.",
    "Critical: the priority label the inbox computes for a row (operations_priority_label_for_row) equals Critical.",
    "Escalation and secondary intents: the current pipeline has no such outputs, so they are predicted as absent.",
    "Precision of a label that was never predicted is 0. Macro F1 averages labels with gold support. Unmapped predictions count as errors.",
    "Offline: no attachments; every network and database connection is blocked, so load and customer lookups report unavailable.",
]


def _round(value):
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, dict):
        return {key: _round(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_round(item) for item in value]
    return value


def code_revision(output_dir_relative: str) -> dict:
    def git(*args):
        return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True).stdout
    try:
        sha = git("rev-parse", "HEAD").strip()
        changes = [line for line in git("status", "--porcelain").splitlines()
                   if not line[3:].startswith(output_dir_relative)]
    except (OSError, subprocess.CalledProcessError):
        return {"git_sha": "unavailable", "worktree_dirty": None}
    return {"git_sha": sha, "worktree_dirty": bool(changes)}


def _slice(rows, taxonomy: Taxonomy) -> dict:
    gold_intent = [r["gold"]["intent"] for r in rows]
    pred_intent = [r["predicted"]["intent"] for r in rows]
    intent = metrics.classification_report(gold_intent, pred_intent, labels=taxonomy.intents)
    return {
        "items": len(rows),
        "intent_accuracy": intent["accuracy"],
        "intent_macro_f1": intent["macro_f1"],
        "routing_accuracy": metrics.exact_match([r["gold"]["department"] for r in rows],
                                                [r["predicted"]["department"] for r in rows])["accuracy"],
        "critical_recall": metrics.binary_detection([r["gold"]["critical"] for r in rows],
                                                    [r["predicted"]["critical"] for r in rows])["recall"],
    }


def evaluate(dataset: Dataset, taxonomy: Taxonomy, *, output_dir_relative: str) -> dict:
    attempts: dict = {}
    rows = []
    with offline(attempts):
        for item in dataset.items:
            rows.append({"id": item["id"], "tags": item.get("tags", []), "gold": item["labels"],
                         "predicted": predict(item, taxonomy)})

    def column(side, key):
        return [r[side][key] for r in rows]

    departments = list(taxonomy.departments)
    multi = [r for r in rows if r["gold"]["secondary_intents"]]
    results = {
        "intent": metrics.classification_report(column("gold", "intent"), column("predicted", "intent"),
                                                labels=taxonomy.intents),
        "routing": metrics.classification_report(column("gold", "department"), column("predicted", "department"),
                                                 labels=departments),
        "critical": metrics.binary_detection(column("gold", "critical"), column("predicted", "critical")),
        "escalation": {**metrics.binary_detection(column("gold", "escalate"), column("predicted", "escalate")),
                       "implemented_in_pipeline": False},
        "review_routing": metrics.binary_detection(column("gold", "needs_review"), column("predicted", "needs_review")),
        "false_archive": metrics.false_archive(column("gold", "department"), column("predicted", "department")),
        "language_detection": metrics.classification_report(column("gold", "language"),
                                                            column("predicted", "language"), labels=LANGUAGES),
        "by_language": {lang: _slice([r for r in rows if r["gold"]["language"] == lang], taxonomy)
                        for lang in LANGUAGES},
        "multi_intent": {
            "items": len(multi),
            "primary_accuracy": metrics.exact_match([r["gold"]["intent"] for r in multi],
                                                    [r["predicted"]["intent"] for r in multi])["accuracy"],
            "secondary_intents_labelled": sum(len(r["gold"]["secondary_intents"]) for r in multi),
            "secondary_intents_detected": 0,
            "implemented_in_pipeline": False,
        },
        "existing_load_messages": {
            "intents": list(EXISTING_LOAD_INTENTS),
            "items": sum(1 for r in rows if r["gold"]["intent"] in EXISTING_LOAD_INTENTS),
            "predicted_new_booking": sum(1 for r in rows if r["gold"]["intent"] in EXISTING_LOAD_INTENTS
                                         and r["predicted"]["intent"] == "new_booking"),
        },
        "intents_without_pipeline_type": [i for i in taxonomy.intents
                                          if i not in taxonomy.pipeline_type_to_intent.values()],
    }
    report = {
        "evaluation": "EI-EVAL-01A synthetic classification and routing baseline",
        "code_revision": code_revision(output_dir_relative),
        "dataset": {"id": dataset.dataset_id, "version": dataset.version, "sha256": dataset.sha256,
                    "items": len(dataset.items),
                    "manifest": str(dataset.manifest_path.relative_to(REPO_ROOT))},
        "taxonomy": {"version": taxonomy.version, "sha256": taxonomy.sha256,
                     "file": str(taxonomy.path.relative_to(REPO_ROOT))},
        "pipeline": {"entrypoint": ENTRYPOINT, "blocked_access_attempts": dict(sorted(attempts.items()))},
        "conventions": CONVENTIONS,
        "results": results,
        "items": rows,
    }
    return _round(report)


def comparable(report: dict) -> dict:
    """The report without its code revision, for reproducibility checks."""
    return {key: value for key, value in report.items() if key != "code_revision"}


def to_json(report: dict) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _ordered(section: dict) -> list:
    """Label order for tables: the stored macro_labels (taxonomy order), then
    any other label alphabetically. Independent of dictionary order, so a
    fresh run and the saved JSON render identically."""
    labels = list(section["macro_labels"])
    return labels + sorted(label for label in section["per_class"] if label not in labels)


def _pct(value) -> str:
    return f"{value * 100:.1f}%"


def to_markdown(report: dict) -> str:
    r = report["results"]
    rev = report["code_revision"]
    ds = report["dataset"]
    lines = [
        "# EI-EVAL-01A synthetic baseline",
        "",
        "**Synthetic performance, not operational accuracy.** Every number below is measured on invented "
        "messages written to the labelling guide. It shows how the current rules behave on those messages, "
        "not how they perform on Calitrans email.",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Results generated at | `{rev['git_sha']}`{' (uncommitted changes)' if rev['worktree_dirty'] else ''} |",
        f"| Dataset | {ds['id']} v{ds['version']}, {ds['items']} items, SHA-256 `{ds['sha256']}` |",
        f"| Taxonomy | v{report['taxonomy']['version']}, SHA-256 `{report['taxonomy']['sha256']}` |",
        f"| Pipeline | `{report['pipeline']['entrypoint']}`, offline |",
        f"| Blocked access attempts | database {report['pipeline']['blocked_access_attempts'].get('database', 0)}, "
        f"network {report['pipeline']['blocked_access_attempts'].get('network', 0)} |",
        "",
        "## Headline results",
        "",
        "| Measure | Result |",
        "| --- | --- |",
        f"| Intent accuracy | {_pct(r['intent']['accuracy'])} ({ds['items']} items) |",
        f"| Intent macro F1 | {r['intent']['macro_f1']:.3f} over {len(r['intent']['macro_labels'])} intents |",
        f"| Routing accuracy (department) | {_pct(r['routing']['accuracy'])} |",
        f"| Critical recall / precision | {_pct(r['critical']['recall'])} of {r['critical']['positives']} / "
        f"{_pct(r['critical']['precision'])} of {r['critical']['predicted_positive']} flagged |",
        f"| Escalation recall | {_pct(r['escalation']['recall'])} of {r['escalation']['positives']} "
        "(no escalation signal in the pipeline) |",
        f"| Ambiguous items routed to review | {r['review_routing']['true_positive']} of {r['review_routing']['positives']} |",
        f"| False-archive rate | {_pct(r['false_archive']['rate'])} ({r['false_archive']['archived']} of "
        f"{r['false_archive']['non_archive_items']} messages needing action) |",
        f"| Language detection accuracy | {_pct(r['language_detection']['accuracy'])} |",
        f"| Multiple-intent items: primary correct | {_pct(r['multi_intent']['primary_accuracy'])} of "
        f"{r['multi_intent']['items']}; secondary intents detected 0 of {r['multi_intent']['secondary_intents_labelled']} |",
        "",
        "## By language",
        "",
        "| Language | Items | Intent accuracy | Intent macro F1 | Routing accuracy | Critical recall |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for lang, s in r["by_language"].items():
        lines.append(f"| {lang} | {s['items']} | {_pct(s['intent_accuracy'])} | {s['intent_macro_f1']:.3f} | "
                     f"{_pct(s['routing_accuracy'])} | {_pct(s['critical_recall'])} |")
    lines += ["", "## Per intent", "",
              "Intents marked *new* have no equivalent in the current pipeline, so their recall is 0 by construction.", "",
              "| Intent | Support | Predicted | Precision | Recall | F1 |",
              "| --- | --- | --- | --- | --- | --- |"]
    new = set(r["intents_without_pipeline_type"])
    for label in _ordered(r["intent"]):
        c = r["intent"]["per_class"][label]
        name = f"`{label}`" + (" *new*" if label in new else "")
        lines.append(f"| {name} | {c['support']} | {c['predicted']} | {c['precision']:.3f} | {c['recall']:.3f} | {c['f1']:.3f} |")
    lines += ["", "## Per department", "", "| Department | Support | Predicted | Precision | Recall | F1 |",
              "| --- | --- | --- | --- | --- | --- |"]
    for label in _ordered(r["routing"]):
        c = r["routing"]["per_class"][label]
        lines.append(f"| {label} | {c['support']} | {c['predicted']} | {c['precision']:.3f} | {c['recall']:.3f} | {c['f1']:.3f} |")
    lines += ["", "## Intent confusion matrix", "",
              "Rows are labelled intents; each cell lists what the pipeline predicted and how often. "
              "The full matrix is in `results.json`.", "",
              "| Labelled intent | Predicted (count) |", "| --- | --- |"]
    for gold, row in r["intent"]["confusion"].items():
        cells = ", ".join(f"{'**' + p + '**' if p == gold else p} ({n})" for p, n in row.items())
        lines.append(f"| `{gold}` | {cells} |")
    lines += ["", "## Department confusion matrix", "", "| Labelled department | Predicted (count) |", "| --- | --- |"]
    for gold, row in r["routing"]["confusion"].items():
        cells = ", ".join(f"{'**' + p + '**' if p == gold else p} ({n})" for p, n in row.items())
        lines.append(f"| {gold} | {cells} |")
    el = r["existing_load_messages"]
    lines += ["", "## Limits of this baseline", "",
              f"- **Existing-load messages called New Booking.** {el['predicted_new_booking']} of {el['items']} "
              "messages about an existing load were classified as New Booking. Offline, no load can be matched, "
              "but this report does not establish why each message was misclassified. Observed errors, "
              "controlled-probe evidence and unresolved causes are in "
              f"`docs/email_intelligence/analysis/{ds['id']}.md`.",
              f"- **New intents.** {len(r['intents_without_pipeline_type'])} intents have no pipeline equivalent; "
              "their recall is 0 by construction.",
              "- **Synthetic labels.** One labeller wrote and labelled every message; an owner or independent "
              "spot-check is pending."]
    lines += ["", "## Conventions", ""] + [f"- {c}" for c in report["conventions"]]
    return "\n".join(lines) + "\n"
