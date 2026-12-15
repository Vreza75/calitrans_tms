"""Evaluation metrics for EI-EVAL-01A. Pure functions, no dependencies.

Conventions (stated in every report):
- Precision of a label that was never predicted is 0.0 (no division by zero).
- Macro F1 averages the labels that have gold support in the evaluated set.
- Predictions outside the label set (for example ``unmapped:<type>``) count
  as errors and appear in the confusion matrix.
"""
from __future__ import annotations

from collections import Counter
from typing import Hashable, Sequence


def _check(gold: Sequence, pred: Sequence) -> None:
    if len(gold) != len(pred):
        raise ValueError(f"gold has {len(gold)} items but predictions have {len(pred)}")


def _div(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def _f1(precision: float, recall: float) -> float:
    return _div(2 * precision * recall, precision + recall)


def classification_report(gold: Sequence[str], pred: Sequence[str], *, labels: Sequence[str]) -> dict:
    """Per-label precision, recall and F1; accuracy; macro F1; confusion matrix."""
    _check(gold, pred)
    pairs = list(zip(gold, pred))
    support = Counter(gold)
    predicted = Counter(pred)
    per_class = {}
    for label in labels:
        true_positive = sum(1 for g, p in pairs if g == label and p == label)
        precision = _div(true_positive, predicted[label])
        recall = _div(true_positive, support[label])
        per_class[label] = {
            "support": support[label],
            "predicted": predicted[label],
            "precision": precision,
            "recall": recall,
            "f1": _f1(precision, recall),
        }
    macro_labels = [label for label in labels if support[label]]
    confusion: dict[str, dict[str, int]] = {}
    for g, p in pairs:
        confusion.setdefault(g, {})
        confusion[g][p] = confusion[g].get(p, 0) + 1
    return {
        "items": len(pairs),
        "accuracy": _div(sum(1 for g, p in pairs if g == p), len(pairs)),
        "macro_labels": macro_labels,
        "macro_f1": _div(sum(per_class[label]["f1"] for label in macro_labels), len(macro_labels)),
        "per_class": per_class,
        "confusion": {g: dict(sorted(row.items())) for g, row in sorted(confusion.items())},
    }


def binary_detection(gold: Sequence[bool], pred: Sequence[bool]) -> dict:
    """Recall and precision of a yes/no flag (critical, escalate, review)."""
    _check(gold, pred)
    true_positive = sum(1 for g, p in zip(gold, pred) if g and p)
    positives = sum(1 for g in gold if g)
    predicted_positive = sum(1 for p in pred if p)
    return {
        "positives": positives,
        "predicted_positive": predicted_positive,
        "true_positive": true_positive,
        "recall": _div(true_positive, positives),
        "precision": _div(true_positive, predicted_positive),
    }


def exact_match(gold: Sequence[Hashable], pred: Sequence[Hashable]) -> dict:
    _check(gold, pred)
    correct = sum(1 for g, p in zip(gold, pred) if g == p)
    return {"items": len(gold), "correct": correct, "accuracy": _div(correct, len(gold))}


def false_archive(gold_departments: Sequence[str], pred_departments: Sequence[str], *,
                  archive: str = "Archive") -> dict:
    """Share of messages that need action (gold department is not Archive)
    which the pipeline sent to Archive."""
    _check(gold_departments, pred_departments)
    needing_action = [(g, p) for g, p in zip(gold_departments, pred_departments) if g != archive]
    archived = sum(1 for _, p in needing_action if p == archive)
    return {"non_archive_items": len(needing_action), "archived": archived,
            "rate": _div(archived, len(needing_action))}
