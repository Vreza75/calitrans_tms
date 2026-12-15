"""EI-EVAL-01A: evaluation metric arithmetic, checked against hand-computed values."""
import pytest

from evaluation.inbox_eval import metrics


def test_per_class_precision_recall_f1_by_hand():
    gold = ["a", "a", "b", "b", "c"]
    pred = ["a", "b", "b", "b", "a"]
    result = metrics.classification_report(gold, pred, labels=["a", "b", "c"])
    # a: tp 1, fp 1, fn 1 -> p 0.5, r 0.5, f1 0.5
    assert result["per_class"]["a"] == {"support": 2, "predicted": 2, "precision": 0.5, "recall": 0.5, "f1": 0.5}
    # b: tp 2, fp 1, fn 0 -> p 2/3, r 1, f1 0.8
    assert result["per_class"]["b"]["precision"] == pytest.approx(2 / 3)
    assert result["per_class"]["b"]["recall"] == 1.0
    assert result["per_class"]["b"]["f1"] == pytest.approx(0.8)
    # c: never predicted -> precision 0 by convention, recall 0, f1 0
    assert result["per_class"]["c"] == {"support": 1, "predicted": 0, "precision": 0.0, "recall": 0.0, "f1": 0.0}
    assert result["accuracy"] == pytest.approx(3 / 5)
    assert result["macro_f1"] == pytest.approx((0.5 + 0.8 + 0.0) / 3)


def test_macro_f1_counts_only_labels_with_gold_support():
    result = metrics.classification_report(["a", "a"], ["a", "z"], labels=["a", "b"])
    assert "b" not in result["macro_labels"]
    assert result["macro_labels"] == ["a"]
    assert result["macro_f1"] == pytest.approx(2 * 1.0 * 0.5 / 1.5)


def test_predictions_outside_the_label_set_are_kept_in_the_confusion_matrix():
    result = metrics.classification_report(["a", "b"], ["unmapped:X", "b"], labels=["a", "b"])
    assert result["confusion"]["a"] == {"unmapped:X": 1}
    assert result["confusion"]["b"] == {"b": 1}
    assert result["per_class"]["a"]["recall"] == 0.0


def test_binary_detection_by_hand():
    gold = [True, True, False, False, True]
    pred = [True, False, True, False, False]
    result = metrics.binary_detection(gold, pred)
    assert result == {"positives": 3, "predicted_positive": 2, "true_positive": 1,
                      "recall": pytest.approx(1 / 3), "precision": 0.5}


def test_binary_detection_with_no_predictions_reports_zero_precision():
    result = metrics.binary_detection([True, False], [False, False])
    assert result["precision"] == 0.0 and result["recall"] == 0.0


def test_false_archive_rate_counts_real_requests_sent_to_archive():
    gold = ["Dispatch", "Archive", "Accounting", "Human Review"]
    pred = ["Archive", "Archive", "Archive", "Dispatch"]
    result = metrics.false_archive(gold, pred)
    assert result == {"non_archive_items": 3, "archived": 2, "rate": pytest.approx(2 / 3)}


def test_exact_match_accuracy():
    assert metrics.exact_match(["x", "y", "z"], ["x", "q", "z"]) == {"items": 3, "correct": 2,
                                                                      "accuracy": pytest.approx(2 / 3)}


def test_empty_inputs_do_not_divide_by_zero():
    assert metrics.exact_match([], [])["accuracy"] == 0.0
    assert metrics.false_archive([], [])["rate"] == 0.0
    assert metrics.classification_report([], [], labels=["a"])["macro_f1"] == 0.0


def test_mismatched_lengths_are_rejected():
    with pytest.raises(ValueError):
        metrics.exact_match(["a"], [])
