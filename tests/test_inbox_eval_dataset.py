"""EI-EVAL-01A: the taxonomy and synthetic dataset are valid, pinned and cover the scope."""
import json
from collections import Counter

import pytest

from evaluation.inbox_eval.dataset import (
    REPO_ROOT,
    DatasetError,
    load_dataset,
    load_taxonomy,
    validate_items,
)

TAXONOMY = REPO_ROOT / "evaluation/taxonomy/inbox_v1.json"
MANIFEST = REPO_ROOT / "evaluation/datasets/inbox_synthetic_v1.manifest.json"


@pytest.fixture(scope="module")
def taxonomy():
    return load_taxonomy(TAXONOMY)


@pytest.fixture(scope="module")
def dataset(taxonomy):
    return load_dataset(MANIFEST, taxonomy)


def test_taxonomy_v1_is_approved_with_19_intents(taxonomy):
    data = json.loads(TAXONOMY.read_text(encoding="utf-8"))
    assert taxonomy.version == "1.0.0" and data["status"].startswith("approved")
    assert len(taxonomy.intents) == 19
    assert {"complaint", "status_request", "service_inquiry", "payment_inquiry", "billing_dispute"} <= set(taxonomy.intents)
    assert taxonomy.intent_department["quote_request"] == "Sales"
    assert taxonomy.intent_department["status_request"] == "Dispatch"


def test_every_current_pipeline_request_type_maps_to_one_intent(taxonomy):
    """"Other" is the inbox's placeholder for an unclassified item (treated
    like "Needs Classification"); it is deliberately unmapped, so a prediction
    of it counts as an error."""
    from services.operations_inbox_service import REQUEST_TYPES

    assert set(REQUEST_TYPES) - {"Other"} == set(taxonomy.pipeline_type_to_intent)


def test_every_pipeline_department_maps_to_a_taxonomy_department(taxonomy):
    assert set(taxonomy.pipeline_department_map.values()) <= set(taxonomy.departments)


def test_dataset_matches_its_manifest_hash_and_taxonomy(dataset):
    assert dataset.dataset_id == "inbox_synthetic_v1" and len(dataset.items) == 71


def test_every_intent_appears_in_english_spanish_and_mixed(dataset, taxonomy):
    seen = {(item["labels"]["intent"], item["labels"]["language"]) for item in dataset.items}
    missing = [(i, lang) for i in taxonomy.intents for lang in ("en", "es", "mixed") if (i, lang) not in seen]
    assert missing == []


def test_scope_cases_are_present(dataset):
    tags = Counter(tag for item in dataset.items for tag in item["tags"])
    labels = [item["labels"] for item in dataset.items]
    assert tags["ambiguous"] >= 4
    assert sum(1 for label in labels if label["secondary_intents"]) >= 5
    assert sum(1 for label in labels if label["critical"]) >= 8
    assert tags["false_urgency"] >= 1
    for language in ("en", "es", "mixed"):
        assert any(label["critical"] and label["language"] == language for label in labels)


def test_synthetic_senders_use_reserved_example_domains(dataset):
    for item in dataset.items:
        domain = item["sender"].rsplit("@", 1)[-1].rstrip(">").lower()
        assert domain.endswith(".example"), item["id"]


def test_a_changed_dataset_file_is_rejected(tmp_path, taxonomy):
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    data = (MANIFEST.parent / manifest["data_file"]).read_text(encoding="utf-8")
    (tmp_path / manifest["data_file"]).write_text(data.replace("Katy", "Katie", 1), encoding="utf-8")
    (tmp_path / "m.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(DatasetError, match="SHA-256"):
        load_dataset(tmp_path / "m.json", taxonomy)


@pytest.mark.parametrize("change, message", [
    (lambda i: i["labels"].update(intent="unknown_intent"), "unknown intent"),
    (lambda i: i["labels"].update(department="Accounting"), "department"),
    (lambda i: i["labels"].update(language="fr"), "language"),
    (lambda i: i["labels"].update(critical="yes"), "critical"),
    (lambda i: i["labels"].update(secondary_intents=["nope"]), "secondary"),
    (lambda i: i.update(taxonomy_version="0.9"), "taxonomy_version"),
])
def test_invalid_labels_are_rejected(dataset, taxonomy, change, message):
    item = json.loads(json.dumps(dataset.items[0]))
    change(item)
    with pytest.raises(DatasetError, match=message):
        validate_items([item], taxonomy)
