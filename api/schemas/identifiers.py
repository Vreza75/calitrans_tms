"""Exact PostgreSQL BIGINT identifiers across the Web Inbox API boundary.

A JSON number is parsed into a JavaScript number (IEEE-754 double) in the
browser, which holds integers exactly only up to 2**53 - 1. Above that,
adjacent identifiers collapse: Number("9007199254740995") is
9007199254740996, a different load. So the Web Inbox carries BIGINT
identifiers as canonical decimal strings, and keeps them as exact Python
integers everywhere inside the server.

- BigIntIdOut: an int inside the server, serialized to JSON as a decimal
  string ("9007199254740995").
- BigIntIdIn: request bodies, path and query parameters. Accepts a
  canonical decimal string, or (for existing callers sending ordinary IDs)
  a JSON integer within the JavaScript safe range - a larger JSON integer
  may already have been rounded by its sender, so it is refused. Anything
  outside the signed BIGINT range is refused.

Invalid values fail request validation (422) before any command runs.
"""
from __future__ import annotations

import numbers
import re
from typing import Annotated, Any

from pydantic import BeforeValidator, PlainSerializer, WithJsonSchema
from pydantic_core import PydanticCustomError

BIGINT_MIN = -(2**63)
BIGINT_MAX = 2**63 - 1
JS_MAX_SAFE_INTEGER = 2**53 - 1

# Canonical decimal - exactly one spelling per identifier: optional minus
# on a nonzero value only (no "-0"), no leading zeros, no "+", no
# whitespace, at most 19 digits (range is checked after parsing).
DECIMAL_ID_PATTERN = r"^(0|-?[1-9][0-9]{0,18})$"
_DECIMAL_ID = re.compile(DECIMAL_ID_PATTERN)

_ID_JSON_SCHEMA = {
    "type": "string",
    "pattern": DECIMAL_ID_PATTERN,
    "description": "PostgreSQL BIGINT identifier as a decimal string (exact beyond 2^53).",
    "examples": ["9007199254740993"],
}


def _invalid(message: str) -> PydanticCustomError:
    # PydanticCustomError keeps the 422 error context JSON-serializable (a
    # plain ValueError would put the exception object into exc.errors()).
    return PydanticCustomError("bigint_identifier", message)


def _in_range(value: int) -> int:
    if not BIGINT_MIN <= value <= BIGINT_MAX:
        raise _invalid("identifier is outside the PostgreSQL BIGINT range")
    return value


def parse_identifier(value: Any) -> int:
    """Validate an incoming identifier and return it as an exact int."""
    if isinstance(value, bool):
        raise _invalid("identifier must be a decimal string")
    if isinstance(value, int):
        if abs(value) > JS_MAX_SAFE_INTEGER:
            raise _invalid("identifiers beyond 2^53 - 1 must be sent as decimal strings")
        return _in_range(value)
    if isinstance(value, str):
        if not _DECIMAL_ID.fullmatch(value):
            raise _invalid("identifier must be a canonical decimal integer string")
        return _in_range(int(value))
    raise _invalid("identifier must be a decimal string")


def _exact_internal(value: Any) -> int:
    """Response values come from PostgreSQL as Python ints; anything else
    (a float in particular) means precision may already be lost."""
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise _invalid("identifier must be an exact integer")
    return _in_range(int(value))


BigIntIdIn = Annotated[int, BeforeValidator(parse_identifier), WithJsonSchema(_ID_JSON_SCHEMA)]

BigIntIdOut = Annotated[
    int,
    BeforeValidator(_exact_internal),
    PlainSerializer(lambda value: str(value), return_type=str, when_used="json"),
    WithJsonSchema(_ID_JSON_SCHEMA),
]
