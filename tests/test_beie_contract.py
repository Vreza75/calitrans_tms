"""EI-ARCH-02: TMS consumer of BEIE contract v1 (pinned in contracts/beie/v1).

Validation only: no database, network or command is involved."""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import re
import typing
from pathlib import Path

import pytest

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
    assert case["rule"] in {"schema", "wire", "semantic"}
    with pytest.raises(InvalidBeieEvent) as rejected:
        parse_beie_event(case["event"])
    assert any(case["expected_error"] in problem for problem in rejected.value.problems), rejected.value.problems


_FACETS = ("pattern", "minLength", "maxLength", "minimum", "maximum", "minItems", "maxItems", "maxProperties")


def _resolve(node: dict, defs: dict) -> dict:
    while "$ref" in node:
        node = defs[node["$ref"].split("/")[-1]]
    return node


def _facets(node: dict, defs: dict) -> dict:
    """Comparable facets of one schema node, from either the BEIE schema or
    the pydantic-generated one: type, nullability, pattern, lengths, bounds,
    enum, and the item and value nodes of arrays and maps. Object-level anyOf
    (intent and entity states) is enforced by code and checked by fixtures."""
    node = _resolve(node, defs)
    out: dict = {"nullable": False}
    if "anyOf" in node and "properties" not in node:
        branches = [_resolve(b, defs) for b in node["anyOf"]]
        out["nullable"] = any(b.get("type") == "null" for b in branches)
        merged: dict = {}
        types = set()
        for branch in (b for b in branches if b.get("type") != "null"):
            inner = _facets(branch, defs)
            out["nullable"] = out["nullable"] or inner.pop("nullable")
            types.add(inner.pop("type", None))
            merged.update(inner)
        if types == {"integer", "number"}:
            merged["type"] = "number"
        elif len(types) == 1:
            merged["type"] = types.pop()
        else:
            merged["type"] = tuple(sorted(map(str, types)))
        node = {**{k: v for k, v in node.items() if k != "anyOf"}, **merged}
    out["type"] = node.get("type")
    for key in _FACETS:
        if key in node:
            out[key] = node[key]
    if "ge" in node:  # pydantic writes ge/le on unions
        out["minimum"] = node["ge"]
    if "le" in node:
        out["maximum"] = node["le"]
    if "const" in node:
        out["enum"] = (node["const"],)
    elif "enum" in node:
        out["enum"] = tuple(node["enum"])
    elif out["type"] == "integer" and "minimum" in out and out.get("minimum") == out.get("maximum"):
        out["enum"] = (out["minimum"],)
    if "enum" in out:
        out["type"] = type(out["enum"][0]).__name__
        out.pop("minimum", None)
        out.pop("maximum", None)
    if out["type"] == "array" and "items" in node:
        out["items"] = _facets(node["items"], defs)
    if isinstance(node.get("additionalProperties"), dict):
        out["values"] = _facets(node["additionalProperties"], defs)
    if "properties" in node:
        out["object"] = node
    return out


def _strip(facets: dict) -> dict:
    """Facets without nested objects, for a direct comparison."""
    flat = {k: v for k, v in facets.items() if k not in {"object", "items"}}
    if "items" in facets:
        flat["items"] = _strip(facets["items"])
    return flat


def _compare(beie: dict, beie_defs: dict, tms: dict, tms_defs: dict, path: str) -> list[str]:
    a, b = _facets(beie, beie_defs), _facets(tms, tms_defs)
    problems = [] if _strip(a) == _strip(b) else [f"{path}: {_strip(a)} != {_strip(b)}"]
    obj_a = a.get("object") or (a.get("items") or {}).get("object")
    obj_b = b.get("object") or (b.get("items") or {}).get("object")
    if (obj_a is None) != (obj_b is None):
        return problems + [f"{path}: object on one side only"]
    if obj_a is not None:
        if set(obj_a["properties"]) != set(obj_b["properties"]):
            problems.append(f"{path}: fields {sorted(obj_a['properties'])} != {sorted(obj_b['properties'])}")
        if set(obj_a.get("required", [])) != set(obj_b.get("required", [])):
            problems.append(f"{path}: required differs")
        if (obj_a.get("additionalProperties") is False) != (obj_b.get("additionalProperties") is False):
            problems.append(f"{path}: closedness differs")
        for name in sorted(set(obj_a["properties"]) & set(obj_b["properties"])):
            problems += _compare(
                obj_a["properties"][name], beie_defs, obj_b["properties"][name], tms_defs, f"{path}.{name}"
            )
    return problems


@pytest.mark.parametrize("event_type", sorted(EVENT_MODELS))
def test_models_match_the_pinned_schema_facet_for_facet(event_type):
    """Fields, required sets, closedness, nullability, patterns, lengths,
    numeric bounds and enums agree recursively with the pinned schema."""
    tms = EVENT_MODELS[event_type].model_json_schema(by_alias=True, mode="validation")
    beie = SCHEMA["$defs"][event_type]
    assert _compare(beie, SCHEMA["$defs"], tms, tms.get("$defs", {}), event_type) == []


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


jsonschema = pytest.importorskip("jsonschema")  # already locked (via streamlit/altair); no new dependency


def _full_string_pattern(validator, pattern, instance, schema):
    if validator.is_type(instance, "string") and not re.fullmatch(pattern, instance):
        yield jsonschema.ValidationError(f"{instance!r} does not fully match {pattern!r}")


FULL_MATCH = jsonschema.validators.extend(jsonschema.Draft202012Validator, {"pattern": _full_string_pattern})


def test_pinned_schema_is_valid_draft_2020_12():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.stem)
def test_standard_validator_accepts_every_valid_example(path):
    assert FULL_MATCH(SCHEMA).is_valid(_load(path))
    assert jsonschema.Draft202012Validator(SCHEMA).is_valid(_load(path))


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_standard_validator_rejects_exactly_the_schema_layer(path):
    """Draft 2020-12 keywords with full-string patterns reject every
    schema-rule fixture and none of the semantic ones, which is why the
    consumer adds the wire and semantic layers."""
    case = _load(path)
    verdict = FULL_MATCH(SCHEMA).is_valid(case["event"])
    if case["rule"] == "schema":
        assert not verdict
    if case["rule"] == "semantic":
        assert verdict


@pytest.mark.parametrize("name", ["float_uid", "float_sequence", "nan_confidence"])
def test_wire_rules_are_beyond_json_schema(name):
    """JSON Schema treats 1.0 as an integer and does not exclude NaN; only the
    wire layer (both repositories) rejects these."""
    case = _load(CONTRACT / "examples" / "invalid" / f"{name}.json")
    assert FULL_MATCH(SCHEMA).is_valid(case["event"])


def test_stock_python_validators_let_a_trailing_newline_through_a_pattern():
    """Python re lets $ match before a final newline; the contract requires a
    full-string match, which both consumers apply."""
    case = _load(CONTRACT / "examples" / "invalid" / "trailing_newline_occurred_at.json")
    assert jsonschema.Draft202012Validator(SCHEMA).is_valid(case["event"])
    assert not FULL_MATCH(SCHEMA).is_valid(case["event"])


@pytest.mark.parametrize("value", ["\ud800", "\udfff", {"bad\ud800": 1}, ["nested\udfff"]])
def test_surrogates_are_rejected_at_their_wire_path(value):
    event = _received()
    event["payload"]["headers"]["subject"] = value
    with pytest.raises(InvalidBeieEvent) as rejected:
        parse_beie_event(event)
    assert rejected.value.problems[0].startswith("$.payload.headers.subject")
    assert "surrogate code point" in rejected.value.problems[0]


def test_escaped_surrogate_pair_decodes_to_a_valid_scalar():
    event = _received()
    subject = json.loads(r'"\ud83d\ude9a"')
    event["payload"]["headers"]["subject"] = subject
    assert parse_beie_event(event).payload.headers.subject == subject
