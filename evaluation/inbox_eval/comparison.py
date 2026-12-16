"""EI-EVAL-01B: compare the offline, controlled-match and database-aware
conditions, and render the report. Deterministic: no timestamps, sorted keys,
floats rounded to 4 places. Execution time is printed by the CLI, never stored.
"""
from __future__ import annotations

import json
from collections import Counter

from evaluation.inbox_eval import metrics
from evaluation.inbox_eval.adapter import ENTRYPOINT
from evaluation.inbox_eval.context import SCENARIOS, Context
from evaluation.inbox_eval.dataset import LANGUAGES, REPO_ROOT, Dataset, Taxonomy, sha256_file
from evaluation.inbox_eval.report import _round, code_revision

BASELINE_RESULTS = "evaluation/results/inbox_synthetic_v1/results.json"
HEADLINE = ("offline", "controlled", "database:unique")

CONVENTIONS = [
    "Synthetic data only. The conditions differ only in load and customer context; messages, labels and the pipeline are identical.",
    "offline: EI-EVAL-01A semantics, every lookup blocked. controlled: offline, but the classification-stage load matcher returns the message's correct load (or no match); the later customer-authority step still runs offline. database:<scenario>: the unmodified pipeline against a disposable PostgreSQL database seeded for each message (see the seed context).",
    "Expected load: the message's referenced load in the unique and unique_no_reference scenarios (and for offline and controlled); no load in ambiguous, conflicting and unmatched.",
    "Final load: the load the work item ends up linked to. A link with routing state needs_confirmation is for dispatcher review; only authorized means the command guard would accept a change now.",
    "Customer identification: only a verified customer (an explicit customer label) counts, compared with the sender's customer in the seed context. Weak, sender-derived candidates are counted, not graded: the pipeline itself does not treat them as identification.",
    "Load-link precision: correct links / all links. Recall: correct links / messages with an expected load. Abstention: messages with seeded but non-matching loads that end with no link.",
    "Observations only. Causes are discussed, as hypotheses, in docs/email_intelligence/analysis/.",
]


def _customer_key(name):
    from services.load_matching_service import customer_identity_key

    return customer_identity_key(name) if name else ""


def condition_metrics(rows: list[dict], taxonomy: Taxonomy, context: Context) -> dict:
    gold_intent = [r["gold"]["intent"] for r in rows]
    pred_intent = [r["predicted"]["intent"] for r in rows]
    intent = metrics.classification_report(gold_intent, pred_intent, labels=taxonomy.intents)
    referring = [r for r in rows if context.message(r["id"])["expected_load"] is not None]
    seeded = [r for r in rows if context.message(r["id"])["loads"]]

    def link(r):
        return r["predicted"]["context"]["final_load_id"]

    correct = sum(1 for r in rows if link(r) is not None and link(r) == r["expected_load_id"])
    links = sum(1 for r in rows if link(r) is not None)
    expected = sum(1 for r in rows if r["expected_load_id"] is not None)
    no_expected_with_loads = [r for r in seeded if r["expected_load_id"] is None]
    gold_customer = [_customer_key(r["expected_customer"]) for r in rows]
    statuses = [r["predicted"]["context"]["classification_match"]["customer_status"] for r in rows]
    pred_customer = [r["predicted"]["context"]["classification_match"]["customer_key"] if status == "verified"
                     else "" for r, status in zip(rows, statuses)]
    customer_tp = sum(1 for g, p in zip(gold_customer, pred_customer) if g and p == g)
    customer_predicted = sum(1 for p in pred_customer if p)
    customer_gold = sum(1 for g in gold_customer if g)
    return {
        "items": len(rows),
        "intent_accuracy": intent["accuracy"],
        "intent_macro_f1": intent["macro_f1"],
        "intent_recall": {label: intent["per_class"][label]["recall"] for label in taxonomy.intents},
        "routing_accuracy": metrics.exact_match([r["gold"]["department"] for r in rows],
                                                [r["predicted"]["department"] for r in rows])["accuracy"],
        "by_language": {
            lang: {
                "items": len(sub),
                "intent_accuracy": metrics.exact_match([r["gold"]["intent"] for r in sub],
                                                       [r["predicted"]["intent"] for r in sub])["accuracy"],
                "intent_macro_f1": metrics.classification_report(
                    [r["gold"]["intent"] for r in sub], [r["predicted"]["intent"] for r in sub],
                    labels=taxonomy.intents)["macro_f1"],
                "routing_accuracy": metrics.exact_match([r["gold"]["department"] for r in sub],
                                                        [r["predicted"]["department"] for r in sub])["accuracy"],
            }
            for lang in LANGUAGES
            for sub in [[r for r in rows if r["gold"]["language"] == lang]]
        },
        "incorrect_new_booking": {
            "all_messages": sum(1 for g, p in zip(gold_intent, pred_intent) if p == "new_booking" and g != "new_booking"),
            "messages_referring_to_a_load": sum(1 for r in referring if r["predicted"]["intent"] == "new_booking"
                                                and r["gold"]["intent"] != "new_booking"),
            "messages_referring_to_a_load_total": len(referring),
        },
        "critical": metrics.binary_detection([r["gold"]["critical"] for r in rows],
                                             [r["predicted"]["critical"] for r in rows]),
        "escalation": metrics.binary_detection([r["gold"]["escalate"] for r in rows],
                                               [r["predicted"]["escalate"] for r in rows]),
        "review_routing": metrics.binary_detection([r["gold"]["needs_review"] for r in rows],
                                                   [r["predicted"]["needs_review"] for r in rows]),
        "load_link": {
            "expected": expected,
            "links": links,
            "correct": correct,
            "incorrect": links - correct,
            "precision": correct / links if links else 0.0,
            "recall": correct / expected if expected else 0.0,
            "authorized": sum(1 for r in rows if r["predicted"]["context"]["routing_state"] == "authorized"),
            "needs_confirmation": sum(1 for r in rows if link(r) is not None
                                      and r["predicted"]["context"]["routing_state"] == "needs_confirmation"),
            "abstention": {
                "items": len(no_expected_with_loads),
                "no_link": sum(1 for r in no_expected_with_loads if link(r) is None),
            },
        },
        "classification_match_outcomes": dict(sorted(Counter(
            r["predicted"]["context"]["classification_match"]["outcome"] for r in rows).items())),
        "routing_states": dict(sorted(Counter(
            f"{r['predicted']['context']['routing_state'] or 'none'}:{r['predicted']['context']['routing_basis'] or '-'}"
            for r in rows).items())),
        "customer_identification": {
            "expected": customer_gold,
            "identified": customer_predicted,
            "correct": customer_tp,
            "precision": customer_tp / customer_predicted if customer_predicted else 0.0,
            "recall": customer_tp / customer_gold if customer_gold else 0.0,
            "weak_candidates": sum(1 for status in statuses if status == "weak"),
            "statuses": dict(sorted(Counter(status or "none" for status in statuses).items())),
        },
    }


def _verdict(gold, before, after) -> str:
    if before == after:
        return "unchanged correct" if before == gold else "unchanged wrong"
    if after == gold:
        return "fixed"
    if before == gold:
        return "broken"
    return "changed, still wrong"


def transitions(conditions: dict) -> dict:
    offline = {r["id"]: r for r in conditions["offline"]}
    result = {}
    for name in ("controlled", "database:unique"):
        rows = {r["id"]: r for r in conditions[name]}
        summary = Counter(_verdict(offline[i]["gold"]["intent"], offline[i]["predicted"]["intent"],
                                   rows[i]["predicted"]["intent"]) for i in sorted(rows))
        result[f"offline->{name}"] = {"intent": dict(sorted(summary.items())), "department": dict(sorted(Counter(
            _verdict(offline[i]["gold"]["department"], offline[i]["predicted"]["department"],
                     rows[i]["predicted"]["department"]) for i in sorted(rows)).items()))}
    return result


def _compact(r: dict) -> dict:
    p, c = r["predicted"], r["predicted"]["context"]
    return {"intent": p["intent"], "department": p["department"], "critical": p["critical"],
            "needs_review": p["needs_review"], "request_type": p["pipeline"]["request_type"],
            "match_outcome": c["classification_match"]["outcome"],
            "routing_load_id": c["classification_match"]["routing_load_id"],
            "final_load_id": c["final_load_id"], "expected_load_id": r["expected_load_id"],
            "routing_state": c["routing_state"], "routing_basis": c["routing_basis"],
            "customer_status": c["classification_match"]["customer_status"],
            "customer_key": c["classification_match"]["customer_key"]}


def baseline_check(offline_rows: list[dict]) -> dict:
    """The offline condition must reproduce the committed EI-EVAL-01A items."""
    path = REPO_ROOT / BASELINE_RESULTS
    committed = json.loads(path.read_text(encoding="utf-8"))
    ours = {r["id"]: {k: v for k, v in r["predicted"].items() if k != "context"} for r in offline_rows}
    theirs = {r["id"]: r["predicted"] for r in committed["items"]}
    return {"file": BASELINE_RESULTS, "sha256": sha256_file(path),
            "offline_condition_reproduces_baseline": _round(ours) == theirs}


def build_report(dataset: Dataset, taxonomy: Taxonomy, context: Context, conditions: dict,
                 database_audit: dict, attempts: dict, *, output_dir_relative: str,
                 environment: dict | None = None) -> dict:
    per_item = []
    for item in dataset.items:
        entry = {"id": item["id"], "gold": item["labels"],
                 "expected_customer": context.message(item["id"])["customer"], "predictions": {}}
        for name, rows in conditions.items():
            entry["predictions"][name] = _compact(next(r for r in rows if r["id"] == item["id"]))
        per_item.append(entry)
    report = {
        "evaluation": "EI-EVAL-01B context-aware classification, matching and routing comparison",
        "code_revision": code_revision(output_dir_relative),
        # Where the results were produced. Recorded, but not part of result
        # equivalence: the same predictions must hold on PostgreSQL 16 and 17.
        "environment": dict(sorted((environment or {}).items())),
        "dataset": {"id": dataset.dataset_id, "version": dataset.version, "sha256": dataset.sha256,
                    "items": len(dataset.items)},
        "taxonomy": {"version": taxonomy.version, "sha256": taxonomy.sha256},
        "seed_context": {"id": context.context_id, "version": context.version, "sha256": context.sha256,
                         "manifest": str(context.manifest_path.relative_to(REPO_ROOT)),
                         "scenarios": list(SCENARIOS)},
        "baseline": baseline_check(conditions["offline"]),
        "database": database_audit,
        "pipeline": {"entrypoint": ENTRYPOINT, "access_attempts": attempts},
        "conventions": CONVENTIONS,
        "conditions": {name: condition_metrics(rows, taxonomy, context) for name, rows in conditions.items()},
        "transitions": transitions(conditions),
        "items": per_item,
    }
    return _round(report)


# --- rendering -----------------------------------------------------------------

def _pct(value) -> str:
    return f"{value * 100:.1f}%"


def to_markdown(report: dict) -> str:
    c = report["conditions"]
    db = report["database"]
    names = list(HEADLINE)
    scenarios = [f"database:{s}" for s in report["seed_context"]["scenarios"]]
    lines = [
        "# EI-EVAL-01B context-aware evaluation",
        "",
        "**Synthetic data; observations only.** The same 71 messages, labels and unmodified pipeline under "
        "three conditions: no context (offline), a controlled correct load match, and a seeded disposable "
        "PostgreSQL database. Causal hypotheses are in the analysis document, not here.",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Results generated at | `{report['code_revision']['git_sha']}`"
        f"{' (uncommitted changes)' if report['code_revision']['worktree_dirty'] else ''} |",
        f"| Dataset | {report['dataset']['id']} v{report['dataset']['version']}, SHA-256 `{report['dataset']['sha256']}` |",
        f"| Taxonomy | v{report['taxonomy']['version']}, SHA-256 `{report['taxonomy']['sha256']}` |",
        f"| Seed context | {report['seed_context']['id']} v{report['seed_context']['version']}, "
        f"SHA-256 `{report['seed_context']['sha256']}` |",
        f"| EI-EVAL-01A baseline | `{report['baseline']['file']}` (SHA-256 `{report['baseline']['sha256']}`); "
        f"offline condition reproduces it: {'yes' if report['baseline']['offline_condition_reproduces_baseline'] else 'NO'} |",
        f"| Database | PostgreSQL {report['environment'].get('postgresql_major', 'unknown')} (where these results "
        f"were generated), disposable; {db['messages_checked']} message runs; "
        f"mutations detected {db['mutations_detected']}; read-only rejections {db['read_only_rejections']}; "
        f"target fresh before migrations: {'yes' if db['target']['fresh_before_migrations'] else 'NO'}; "
        f"read-only setting reset: {'yes' if db['target']['read_only_setting_reset'] else 'NO'}; "
        f"teardown: {db['teardown']} |",
        "",
        "## Three conditions",
        "",
        "| Measure | " + " | ".join(names) + " |",
        "| --- |" + " --- |" * len(names),
    ]

    def row(label, fn):
        lines.append(f"| {label} | " + " | ".join(fn(c[n]) for n in names) + " |")

    def srow(label, fn):
        lines.append(f"| {label} | " + " | ".join(fn(c[n]) for n in scenarios) + " |")

    measures = [
        ("Intent accuracy", lambda m: _pct(m["intent_accuracy"])),
        ("Intent macro F1", lambda m: f"{m['intent_macro_f1']:.3f}"),
        ("Department routing accuracy", lambda m: _pct(m["routing_accuracy"])),
        ("Incorrect New Booking (all)", lambda m: str(m["incorrect_new_booking"]["all_messages"])),
        ("Incorrect New Booking (messages referring to a load)",
         lambda m: f"{m['incorrect_new_booking']['messages_referring_to_a_load']} of "
                   f"{m['incorrect_new_booking']['messages_referring_to_a_load_total']}"),
        ("Load links: correct / all links", lambda m: f"{m['load_link']['correct']} / {m['load_link']['links']}"),
        ("Load-link precision", lambda m: _pct(m["load_link"]["precision"])),
        ("Load-link recall", lambda m: _pct(m["load_link"]["recall"])),
        ("Links needing customer confirmation", lambda m: str(m["load_link"]["needs_confirmation"])),
        ("Authorized links", lambda m: str(m["load_link"]["authorized"])),
        ("Verified customer identification precision / recall",
         lambda m: f"{_pct(m['customer_identification']['precision'])} / {_pct(m['customer_identification']['recall'])}"),
        ("Weak (sender-derived) customer candidates", lambda m: str(m["customer_identification"]["weak_candidates"])),
        ("Critical recall", lambda m: _pct(m["critical"]["recall"])),
        ("Escalation recall", lambda m: _pct(m["escalation"]["recall"])),
        ("Ambiguous messages routed to review", lambda m: f"{m['review_routing']['true_positive']} of {m['review_routing']['positives']}"),
    ]
    for label, fn in measures:
        row(label, fn)
    lines += ["", "## Database scenarios", "",
              "| Measure | " + " | ".join(s.split(":", 1)[1] for s in scenarios) + " |",
              "| --- |" + " --- |" * len(scenarios)]
    for label, fn in measures[:11]:
        srow(label, fn)
    srow("Abstention (no link where none is correct)",
         lambda m: f"{m['load_link']['abstention']['no_link']} of {m['load_link']['abstention']['items']}")
    lines += ["", "## Classification-stage match outcomes", "",
              "| Condition | Outcomes (count) |", "| --- | --- |"]
    for n in names + scenarios[1:]:
        lines.append(f"| {n} | " + ", ".join(f"{k} ({v})" for k, v in c[n]["classification_match_outcomes"].items()) + " |")
    lines += ["", "## Routing state of the final link", "", "| Condition | State:reason (count) |", "| --- | --- |"]
    for n in names + scenarios[1:]:
        lines.append(f"| {n} | " + ", ".join(f"{k} ({v})" for k, v in c[n]["routing_states"].items()) + " |")
    lines += ["", "## By language", "", "| Language | " + " | ".join(
        f"{n} intent acc. / macro F1 / routing" for n in names) + " |", "| --- |" + " --- |" * len(names)]
    for lang in LANGUAGES:
        lines.append(f"| {lang} ({c['offline']['by_language'][lang]['items']}) | " + " | ".join(
            f"{_pct(c[n]['by_language'][lang]['intent_accuracy'])} / {c[n]['by_language'][lang]['intent_macro_f1']:.3f} / "
            f"{_pct(c[n]['by_language'][lang]['routing_accuracy'])}" for n in names) + " |")
    lines += ["", "## Per-intent recall", "", "| Intent | " + " | ".join(names) + " |", "| --- |" + " --- |" * len(names)]
    for label in sorted(c["offline"]["intent_recall"]):  # independent of dictionary order
        lines.append(f"| `{label}` | " + " | ".join(f"{c[n]['intent_recall'][label]:.3f}" for n in names) + " |")
    lines += ["", "## Prediction transitions from offline", "", "| Comparison | Intent | Department |", "| --- | --- | --- |"]
    for key, t in report["transitions"].items():
        lines.append(f"| {key} | " + ", ".join(f"{k} {v}" for k, v in t["intent"].items()) + " | "
                     + ", ".join(f"{k} {v}" for k, v in t["department"].items()) + " |")
    lines += ["", "### Messages whose intent or link changes", "",
              "| Message | Labelled intent | offline | controlled | database:unique | Final link (expected) |",
              "| --- | --- | --- | --- | --- | --- |"]
    for item in report["items"]:
        p = item["predictions"]
        chain = [p[n]["intent"] for n in names]
        db_link = p["database:unique"]["final_load_id"]
        if len(set(chain)) > 1 or db_link is not None:
            lines.append(f"| `{item['id']}` | {item['gold']['intent']} | " + " | ".join(chain)
                         + f" | {db_link if db_link is not None else '-'} ({p['database:unique']['expected_load_id'] if p['database:unique']['expected_load_id'] is not None else '-'}) |")
    lines += ["", "Every message's predictions under every condition are in `results.json`.",
              "", "## Conventions", ""] + [f"- {x}" for x in report["conventions"]]
    return "\n".join(lines) + "\n"


METADATA_KEYS = ("code_revision", "environment")


def comparable(report: dict) -> dict:
    """The report without where and from which revision it was produced:
    the business results that must reproduce on any supported environment."""
    return {key: value for key, value in report.items() if key not in METADATA_KEYS}


def with_metadata_of(report: dict, committed: dict) -> dict:
    """A fresh report carrying the committed metadata, for rendering checks."""
    return {**report, **{key: committed[key] for key in METADATA_KEYS if key in committed}}


def to_json(report: dict) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
