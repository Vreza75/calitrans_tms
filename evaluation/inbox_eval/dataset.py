"""Load and validate the taxonomy and a labelled dataset (EI-EVAL-01A).

The dataset file must match the SHA-256 in its manifest, so a labelled item
cannot change without a new dataset version.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LANGUAGES = ("en", "es", "mixed")
REVIEW_DEPARTMENT = "Human Review"


class DatasetError(ValueError):
    """The taxonomy, manifest or dataset is inconsistent."""


@dataclass(frozen=True)
class Taxonomy:
    path: Path
    sha256: str
    version: str
    intents: tuple[str, ...]
    departments: tuple[str, ...]
    intent_department: dict
    pipeline_type_to_intent: dict
    pipeline_department_map: dict


@dataclass(frozen=True)
class Dataset:
    manifest_path: Path
    dataset_id: str
    version: str
    sha256: str
    items: tuple[dict, ...]
    manifest: dict


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_taxonomy(path: Path) -> Taxonomy:
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    intents = tuple(item["id"] for item in data["intents"])
    if len(set(intents)) != len(intents):
        raise DatasetError("taxonomy has duplicate intent ids")
    departments = tuple(data["departments"])
    intent_department = {item["id"]: item["department"] for item in data["intents"]}
    for intent, department in intent_department.items():
        if department not in departments:
            raise DatasetError(f"intent {intent} names unknown department {department}")
    pipeline_type_to_intent = {}
    for item in data["intents"]:
        if item.get("pipeline_type"):
            if item["pipeline_type"] in pipeline_type_to_intent:
                raise DatasetError(f"pipeline type {item['pipeline_type']} maps to two intents")
            pipeline_type_to_intent[item["pipeline_type"]] = item["id"]
    return Taxonomy(
        path=path,
        sha256=sha256_file(path),
        version=data["version"],
        intents=intents,
        departments=departments,
        intent_department=intent_department,
        pipeline_type_to_intent=pipeline_type_to_intent,
        pipeline_department_map=dict(data["pipeline_department_map"]),
    )


def load_dataset(manifest_path: Path, taxonomy: Taxonomy) -> Dataset:
    manifest_path = Path(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    data_path = manifest_path.parent / manifest["data_file"]
    actual = sha256_file(data_path)
    if actual != manifest["sha256"]:
        raise DatasetError(
            f"{data_path.name} has SHA-256 {actual} but the manifest records {manifest['sha256']}; "
            "a changed dataset needs a new version and manifest")
    if manifest["taxonomy_version"] != taxonomy.version:
        raise DatasetError(
            f"dataset is labelled against taxonomy {manifest['taxonomy_version']}, not {taxonomy.version}")
    items = tuple(json.loads(line) for line in data_path.read_text(encoding="utf-8").splitlines() if line.strip())
    if len(items) != manifest["items"]:
        raise DatasetError(f"manifest records {manifest['items']} items but the file has {len(items)}")
    validate_items(items, taxonomy)
    return Dataset(manifest_path=manifest_path, dataset_id=manifest["dataset_id"], version=manifest["version"],
                   sha256=actual, items=items, manifest=manifest)


def validate_items(items, taxonomy: Taxonomy) -> None:
    ids = [item["id"] for item in items]
    if len(set(ids)) != len(ids):
        raise DatasetError("dataset has duplicate item ids")
    if ids != sorted(ids):
        raise DatasetError("dataset items must be sorted by id")
    for item in items:
        labels = item["labels"]
        where = f"item {item['id']}"
        for key in ("subject", "body", "sender"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise DatasetError(f"{where}: missing {key}")
        if item.get("taxonomy_version") != taxonomy.version:
            raise DatasetError(f"{where}: taxonomy_version {item.get('taxonomy_version')}")
        if labels["intent"] not in taxonomy.intents:
            raise DatasetError(f"{where}: unknown intent {labels['intent']}")
        for secondary in labels["secondary_intents"]:
            if secondary not in taxonomy.intents:
                raise DatasetError(f"{where}: unknown secondary intent {secondary}")
        if labels["language"] not in LANGUAGES:
            raise DatasetError(f"{where}: unknown language {labels['language']}")
        for flag in ("critical", "escalate", "needs_review"):
            if not isinstance(labels[flag], bool):
                raise DatasetError(f"{where}: {flag} must be true or false")
        expected = REVIEW_DEPARTMENT if labels["needs_review"] else taxonomy.intent_department[labels["intent"]]
        if labels["department"] != expected:
            raise DatasetError(f"{where}: department {labels['department']} should be {expected}")
