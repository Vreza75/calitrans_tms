"""BEIE integration contract v1: strict consumer models (EI-ARCH-02).

The schema is owned by BEIE and pinned in contracts/beie/v1 (PIN.json,
MANIFEST.sha256). These models only validate an event; nothing here writes
to the database, creates loads, sends email or confirms a customer. BEIE
suggests and TMS decides (docs/architecture/BEIE_INTEGRATION.md).

Strict, closed models that apply the same three layers as BEIE
(docs/INTEGRATION_CONTRACT.md in BEIE): the schema; wire rules (full-string
patterns, integer tokens only, finite numbers, Unicode scalar strings); and cross-field rules
(evidence_id equals "sha256:" + sha256; asserted or abstained intent;
attachment_index set exactly for attachment entities). Every shared fixture
must get the same verdict, at the same JSON path, in both repositories.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, Mapping, Union

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from pydantic import ValidationError as PydanticValidationError

SCHEMA_VERSION = 1
UINT32 = 4294967295


def _valid_instant(value: str) -> str:
    datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value


Timestamp = Annotated[
    str,
    Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$"),
    AfterValidator(_valid_instant),
]
Uuid = Annotated[
    str, Field(min_length=36, max_length=36, pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
]
Sha256 = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]
EvidenceId = Annotated[str, Field(min_length=71, max_length=71, pattern=r"^sha256:[0-9a-f]{64}$")]
Confidence = Annotated[int | float, Field(ge=0, le=1)]
VersionPin = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}@[1-9][0-9]{0,8}$")]
ShortText = Annotated[str, Field(max_length=998)]
Label = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{0,127}$")]
Index = Annotated[int, Field(ge=0, le=255)]
BeieProducer = Annotated[str, Field(pattern=r"^beie@[0-9a-f]{7,40}$")]
TmsProducer = Annotated[str, Field(pattern=r"^tms@[0-9a-f]{7,40}$")]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


def _evidence_agrees(item):
    if item.evidence_id != f"sha256:{item.sha256}":
        raise ValueError("evidence_id does not match sha256")
    return item


class Address(_Closed):
    address: Annotated[str, Field(min_length=1, max_length=320)]
    name: Annotated[str, Field(max_length=320)]


Addresses = Annotated[list[Address], Field(max_length=100)]


class MessageKey(_Closed):
    account_alias: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
    folder: Annotated[str, Field(min_length=1, max_length=255)]
    uidvalidity: Annotated[int, Field(ge=1, le=UINT32)]
    uid: Annotated[int, Field(ge=1, le=UINT32)]


class RawEvidence(_Closed):
    evidence_id: EvidenceId
    sha256: Sha256
    size: Annotated[int, Field(ge=1, le=4194304)]

    _agree = model_validator(mode="after")(_evidence_agrees)


class Headers(_Closed):
    message_id: ShortText | None
    in_reply_to: Annotated[list[ShortText], Field(max_length=100)]
    references: Annotated[list[ShortText], Field(max_length=500)]
    subject: ShortText | None
    from_: Addresses = Field(alias="from")
    to: Addresses
    cc: Addresses
    sent_at: Timestamp | None


class AttachmentMeta(_Closed):
    index: Index
    filename: ShortText | None
    content_type: Annotated[str, Field(max_length=255)] | None
    inline: bool


class Processing(_Closed):
    version: Annotated[str, Field(pattern=r"^[0-9]{1,9}$")]
    warnings: Annotated[list[Annotated[str, Field(max_length=255)]], Field(max_length=256)]


class ReceivedPayload(_Closed):
    raw: RawEvidence
    acquired_at: Timestamp
    server_received_at: Timestamp | None
    headers: Headers
    current_text: Annotated[str, Field(max_length=20000)]
    current_text_truncated: bool
    quoted_history_present: bool
    attachments: Annotated[list[AttachmentMeta], Field(max_length=256)]
    processing: Processing


class Processor(_Closed):
    rules: VersionPin
    model: VersionPin | None


class Intent(_Closed):
    """Asserted (abstained false, a primary label, a finite confidence) or
    abstained (no primary, confidence or secondary)."""

    primary: Label | None
    secondary: Annotated[list[Label], Field(max_length=16)]
    confidence: Confidence | None
    abstained: bool

    @model_validator(mode="after")
    def _one_state(self):
        if self.abstained and (self.primary is not None or self.confidence is not None or self.secondary):
            raise ValueError("an abstained intent asserts no primary, confidence or secondary")
        if not self.abstained and (self.primary is None or self.confidence is None):
            raise ValueError("an asserted intent needs a primary and a confidence")
        return self


class Entity(_Closed):
    type: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
    value: Annotated[str, Field(min_length=1, max_length=255)]
    source: Literal["subject", "current_text", "attachment"]
    attachment_index: Index | None

    @model_validator(mode="after")
    def _index_matches_source(self):
        if (self.source == "attachment") != (self.attachment_index is not None):
            raise ValueError("attachment_index is set exactly when source is attachment")
        return self


class CustomerCandidate(_Closed):
    """A suggestion only; TMS customer verification decides."""

    name: Annotated[str, Field(min_length=1, max_length=255)]
    basis: Literal["sender_address", "signature", "current_text", "attachment"]


class AttachmentEvidence(_Closed):
    index: Index
    evidence_id: EvidenceId
    sha256: Sha256
    size: Annotated[int, Field(ge=0)]
    status: Literal["extracted", "unsupported", "failed"]
    fields: Annotated[dict[str, Annotated[str, Field(max_length=1000)]], Field(max_length=128)]

    _agree = model_validator(mode="after")(_evidence_agrees)


class EnrichedPayload(_Closed):
    processor: Processor
    language: Literal["en", "es", "mixed", "uncertain"]
    intent: Intent
    entities: Annotated[list[Entity], Field(max_length=256)]
    customer_candidates: Annotated[list[CustomerCandidate], Field(max_length=16)]
    attachments: Annotated[list[AttachmentEvidence], Field(max_length=256)]


class TmsRecord(_Closed):
    type: Literal["order_intake"]
    id: Annotated[int, Field(ge=1)]


class CorrectionPayload(_Closed):
    tms_record: TmsRecord
    target: Literal["intent", "entity", "customer", "field", "reply"]
    field: Label | None
    original_value: Annotated[str, Field(max_length=20000)] | None
    final_value: Annotated[str, Field(max_length=20000)] | None
    reviewer_role: Literal["dispatcher", "manager", "accounting", "admin"]
    corrected_at: Timestamp


# Literal[1] would also accept True (True == 1); a strict int bounded to 1 does not.
One = Annotated[int, Field(strict=True, ge=1, le=1)]


class EmailReceived(_Closed):
    schema_version: One
    event_type: Literal["email.received"]
    event_id: Uuid
    occurred_at: Timestamp
    producer: BeieProducer
    message_key: MessageKey
    sequence: One
    payload: ReceivedPayload


class EmailEnriched(_Closed):
    schema_version: One
    event_type: Literal["email.enriched"]
    event_id: Uuid
    occurred_at: Timestamp
    producer: BeieProducer
    message_key: MessageKey
    sequence: Annotated[int, Field(ge=2)]
    payload: EnrichedPayload


class TmsCorrection(_Closed):
    schema_version: One
    event_type: Literal["tms.correction"]
    event_id: Uuid
    occurred_at: Timestamp
    producer: TmsProducer
    message_key: MessageKey
    payload: CorrectionPayload


BeieEvent = Annotated[Union[EmailReceived, EmailEnriched, TmsCorrection], Field(discriminator="event_type")]
EVENT_MODELS = {"email.received": EmailReceived, "email.enriched": EmailEnriched, "tms.correction": TmsCorrection}
_ADAPTER = TypeAdapter(BeieEvent)


class InvalidBeieEvent(ValueError):
    """The event does not conform to the pinned contract; reject it (422)."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def _problem(error: dict[str, Any]) -> str:
    loc = list(error["loc"])
    if loc and loc[0] in EVENT_MODELS:
        loc = loc[1:]  # the discriminator branch name, not a field
    loc = ["from" if part == "from_" else part for part in loc]
    if error["type"] in {"union_tag_invalid", "union_tag_not_found"}:
        return "$.event_type: unknown event type"
    if error["type"] == "extra_forbidden":
        parent = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in loc[:-1])
        return f"${parent}: unexpected property {loc[-1]}"
    if error["type"] == "value_error":
        path = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in loc)
        return f"${path}: {error['ctx']['error']}"
    if error["type"] == "missing":
        parent = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in loc[:-1])
        return f"${parent}: missing {loc[-1]}"
    path = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in loc)
    return f"${path}: {error['msg']}"


def _require_unicode_scalars(value: Any, path: str = "$") -> None:
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise InvalidBeieEvent([f"{path}: string contains a surrogate code point"]) from None
    elif isinstance(value, Mapping):
        for key, item in value.items():
            _require_unicode_scalars(key, f"{path}[{key!r}]")
            _require_unicode_scalars(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _require_unicode_scalars(item, f"{path}[{index}]")


def parse_beie_event(data: Mapping[str, Any]) -> EmailReceived | EmailEnriched | TmsCorrection:
    """Validate one decoded JSON event against contract v1, or raise
    InvalidBeieEvent naming every problem by JSON path."""
    if not isinstance(data, Mapping):
        raise InvalidBeieEvent(["$: must be an object"])
    _require_unicode_scalars(data)
    if data.get("schema_version") != SCHEMA_VERSION or type(data.get("schema_version")) is not int:
        raise InvalidBeieEvent(["$.schema_version: unsupported schema version"])
    try:
        return _ADAPTER.validate_python(dict(data))
    except PydanticValidationError as exc:
        raise InvalidBeieEvent([_problem(error) for error in exc.errors()]) from None
