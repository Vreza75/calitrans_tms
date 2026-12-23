"""LC-01B.2: version tokens in request bodies.

A version token is the record's `updated_at` exactly as the API returned it
when the operator opened or selected the record. Clients treat it as an
opaque string: they store it and send it back unchanged, never parse it into
a date (a JavaScript Date keeps only milliseconds) or reformat it. The server
compares it for equality inside the write's own transaction. It must carry a
UTC offset (the API always emits one), so it names one exact instant."""
from __future__ import annotations

from typing import Annotated

from pydantic import AwareDatetime, Field

VersionTokenIn = Annotated[
    AwareDatetime,
    Field(
        description=(
            "The record's updated_at exactly as last returned by the API, sent back unchanged. "
            "Stale -> 409 with nothing written; missing -> 422."
        )
    ),
]
