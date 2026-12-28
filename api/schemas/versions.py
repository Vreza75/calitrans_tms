"""M-02 row revisions across the API boundary (LC-01B.2-P2-CLOSURE).

A row revision is the BIGINT `row_revision` PostgreSQL maintains on loads,
work items and order drafts (database/row_revision_migration.sql). It is the
only version token: `updated_at` remains in responses as an audit timestamp.

Like BIGINT identifiers (api/schemas/identifiers.py), revisions travel as
canonical decimal strings so a JavaScript client never rounds them:

- RevisionOut: an int inside the server, serialized as "42".
- RevisionIn: a canonical positive decimal string (or a JSON integer within
  the JavaScript safe range). Missing -> 422; stale -> 409 with nothing
  written.
"""
from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator, PlainSerializer, WithJsonSchema
from pydantic_core import PydanticCustomError

from api.schemas.identifiers import _exact_internal, parse_identifier

REVISION_PATTERN = r"^[1-9][0-9]{0,18}$"

_REVISION_JSON_SCHEMA = {
    "type": "string",
    "pattern": REVISION_PATTERN,
    "description": (
        "Row revision (PostgreSQL BIGINT) as a decimal string, exactly as last returned by the API; "
        "sent back unchanged. Stale -> 409 with nothing written; missing -> 422."
    ),
    "examples": ["42"],
}


def _parse_revision(value: Any) -> int:
    revision = parse_identifier(value)
    if revision < 1:
        raise PydanticCustomError("row_revision", "row revision must be a positive integer")
    return revision


RevisionIn = Annotated[int, BeforeValidator(_parse_revision), WithJsonSchema(_REVISION_JSON_SCHEMA)]

RevisionOut = Annotated[
    int,
    BeforeValidator(_exact_internal),
    PlainSerializer(lambda value: str(value), return_type=str, when_used="json"),
    WithJsonSchema(_REVISION_JSON_SCHEMA),
]
