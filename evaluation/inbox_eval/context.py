"""Seed context for EI-EVAL-01B: synthetic customers and loads, and the
business truth of which customer sent each message and which existing load it
refers to. Pinned by SHA-256 in its manifest and tied to the dataset hash.

Load IDs are deterministic. For each message and scenario the database holds
the background loads (9001...) plus that message's loads (1001...):

- unique:      each referenced load once, owned by the message's customer;
- ambiguous:   each referenced load twice (same identifiers and owner);
- conflicting: each referenced load once, owned by another customer;
- unmatched:   no referenced load;
- unique_no_reference: sensitivity variant of unique, with each load's
  reference number left empty (as a load keyed in by hand may be).

In ``unique`` and ``unique_no_reference`` the referenced load is the correct
match; in the other scenarios the correct outcome is no matched load.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from evaluation.inbox_eval.dataset import Dataset, DatasetError, sha256_file

SCENARIOS = ("unique", "ambiguous", "conflicting", "unmatched", "unique_no_reference")
FIRST_MESSAGE_LOAD_ID = 1001
FIRST_BACKGROUND_LOAD_ID = 9001


@dataclass(frozen=True)
class Context:
    manifest_path: Path
    context_id: str
    version: str
    sha256: str
    data: dict

    def message(self, item_id: str) -> dict:
        return self.data["messages"][item_id]


def load_context(manifest_path: Path, dataset: Dataset) -> Context:
    manifest_path = Path(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    data_path = manifest_path.parent / manifest["data_file"]
    actual = sha256_file(data_path)
    if actual != manifest["sha256"]:
        raise DatasetError(f"{data_path.name} has SHA-256 {actual} but its manifest records {manifest['sha256']}")
    data = json.loads(data_path.read_text(encoding="utf-8"))
    if data["dataset_sha256"] != dataset.sha256 or data["dataset_id"] != dataset.dataset_id:
        raise DatasetError("the seed context was written for a different dataset version")
    if sorted(data["messages"]) != sorted(item["id"] for item in dataset.items):
        raise DatasetError("the seed context does not cover exactly the dataset's messages")
    customers = set(data["customers"])
    for item_id, message in data["messages"].items():
        if message["customer"] is not None and message["customer"] not in customers:
            raise DatasetError(f"{item_id}: unknown customer {message['customer']}")
        expected = message["expected_load"]
        if expected is not None and not (0 <= expected < len(message["loads"])):
            raise DatasetError(f"{item_id}: expected_load is not one of its loads")
        if message["loads"] and message["customer"] is None:
            raise DatasetError(f"{item_id}: loads need a customer")
    if data["conflicting_owner"] not in customers:
        raise DatasetError("conflicting_owner must be a seeded customer")
    return Context(manifest_path=manifest_path, context_id=data["context_id"], version=data["version"],
                   sha256=actual, data=data)


def background_rows(context: Context) -> list[dict]:
    return [{"id": FIRST_BACKGROUND_LOAD_ID + i, **row} for i, row in enumerate(context.data["background_loads"])]


def scenario_rows(context: Context, item_id: str, scenario: str) -> list[dict]:
    """The loads the database holds for this message in this scenario."""
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario}")
    message = context.message(item_id)
    rows = []
    if scenario == "unmatched":
        return rows
    for index, load in enumerate(message["loads"]):
        if scenario == "unique":
            rows.append({"id": FIRST_MESSAGE_LOAD_ID + index, **load, "customer": message["customer"]})
        elif scenario == "unique_no_reference":
            rows.append({"id": FIRST_MESSAGE_LOAD_ID + index, **load, "reference_number": None,
                         "customer": message["customer"]})
        elif scenario == "ambiguous":
            for copy in range(2):
                rows.append({"id": FIRST_MESSAGE_LOAD_ID + 2 * index + copy, **load, "customer": message["customer"]})
        else:  # conflicting
            rows.append({"id": FIRST_MESSAGE_LOAD_ID + index, **load, "customer": context.data["conflicting_owner"]})
    return rows


def expected_load_id(context: Context, item_id: str, scenario: str) -> int | None:
    """The correct matched load: only a unique, correctly owned load."""
    expected = context.message(item_id)["expected_load"]
    if expected is None or scenario not in ("unique", "unique_no_reference"):
        return None
    return FIRST_MESSAGE_LOAD_ID + expected
