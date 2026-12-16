"""EI-ARCH-02: TMS consumer of BEIE contract v1 (pinned in contracts/beie/v1).

Validation only: no database, network or command is involved."""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import typing
from pathlib import Path

import pytest
from pydantic import BaseModel

from api.schemas import beie_events
from api.schemas.beie_events import EVENT_MODELS, InvalidBeieEvent, parse_beie_event

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "beie" / "v1"
SCHEMA = json.loads((CONTRACT / "events.schema.json").read_text(encoding="utf-8"))
VALID = sorted((CONTRACT / "examples" / "valid").glob("*.json"))
INVALID = sorted((CONTRACT / "examples" / "invalid").glob("*.json"))


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_pin_matches_the_manifest_and_the_manifest_matches_every_file():
    manifest = (CONTRACT / "MANIFEST.sha256").read_bytes()
    pin = _load(CONTRACT / "PIN.json")
    assert hashlib.sha256(manifest).hexdigest() == pin["manifest_sha256"]
    assert len(pin["source_commit"]) == 40
    listed = {}
    for line in manifest.decode().splitlines():
        digest, relative = line.split("  ", 1)
        listed[relative] = digest
    on_disk = {
        p.relative_to(CONTRACT).as_posix()
        for p in CONTRACT.rglob("*")
        if p.is_file() and p.name not in {"MANIFEST.sha256", "PIN.json"}
    }
    assert set(listed) == on_disk
    for relative, digest in listed.items():
        assert hashlib.sha256((CONTRACT / relative).read_bytes()).hexdigest() == digest, relative


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.stem)
def test_valid_examples_are_accepted(path):
    event = _load(path)
    parsed = parse_beie_event(event)
    assert isinstance(parsed, EVENT_MODELS[event["event_type"]])
    assert parsed.model_dump(by_alias=True) == event


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_invalid_examples_are_rejected_for_the_stated_reason(path):
    case = _load(path)
    with pytest.raises(InvalidBeieEvent) as rejected:
        parse_beie_event(case["event"])
    assert any(case["expected_error"] in problem for problem in rejected.value.problems), rejected.value.problems


def _model_of(annotation):
    """The BaseModel inside an annotation (list items, optional), if any."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for arg in typing.get_args(annotation):
        inner = _model_of(arg)
        if inner is not None:
            return inner
    return None


def _schema_object(node: dict) -> dict | None:
    while "$ref" in node:
        node = SCHEMA["$defs"][node["$ref"].removeprefix("#/$defs/")]
    if "properties" in node:
        return node
    if node.get("type") == "array":
        return _schema_object(node.get("items", {}))
    for option in node.get("anyOf", []):
        found = _schema_object(option)
        if found is not None:
            return found
    return None


def _compare(model: type[BaseModel], node: dict, path: str) -> list[str]:
    fields = {(f.alias or name): f for name, f in model.model_fields.items()}
    problems = []
    if set(fields) != set(node["properties"]):
        problems.append(f"{path}: fields {sorted(fields)} != schema {sorted(node['properties'])}")
    required = {name for name, f in fields.items() if f.is_required()}
    if required != set(node.get("required", [])):
        problems.append(f"{path}: required differs")
    for name, sub in node["properties"].items():
        child = _schema_object(sub)
        if child is not None and name in fields:
            inner = _model_of(fields[name].annotation)
            if inner is None:
                problems.append(f"{path}.{name}: schema object without a model")
            else:
                problems += _compare(inner, child, f"{path}.{name}")
    return problems


@pytest.mark.parametrize("event_type", sorted(EVENT_MODELS))
def test_models_match_the_pinned_schema_field_for_field(event_type):
    assert _compare(EVENT_MODELS[event_type], SCHEMA["$defs"][event_type], event_type) == []


def test_schema_defines_exactly_the_modelled_event_types():
    assert {name for name in SCHEMA["$defs"] if "." in name} == set(EVENT_MODELS)


def _received() -> dict:
    return _load(CONTRACT / "examples" / "valid" / "email_received_basic.json")


@pytest.mark.parametrize(
    "path,value",
    [
        (("sequence",), True),
        (("schema_version",), True),
        (("schema_version",), "1"),
        (("message_key", "uidvalidity"), 0),
        (("message_key", "uid"), 4294967296),
        (("message_key", "account_alias"), "Dispatch Desk"),
        (("payload", "raw", "size"), "870"),
        (("payload", "acquired_at"), "2026-12-16T15:00:00"),
        (("payload", "acquired_at"), "2026-13-40T15:00:00Z"),
        (("payload", "current_text"), "x" * 20001),
        (("producer",), "tms@0000000"),
    ],
)
def test_strict_values_are_refused(path, value):
    event = copy.deepcopy(_received())
    target = event
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value
    with pytest.raises(InvalidBeieEvent):
        parse_beie_event(event)


def test_non_object_input_is_refused():
    with pytest.raises(InvalidBeieEvent):
        parse_beie_event(["not", "an", "event"])  # type: ignore[arg-type]


def test_consumer_module_has_no_side_effect_imports():
    tree = ast.parse(Path(beie_events.__file__).read_text(encoding="utf-8"))
    imported = {
        (node.module or "").split(".")[0] if isinstance(node, ast.ImportFrom) else alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert imported <= {"__future__", "datetime", "typing", "pydantic"}
