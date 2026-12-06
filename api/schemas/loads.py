from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel

from api.schemas.pagination import PageOut
from application.loads.models import (
    LoadCommunication,
    LoadDetail,
    LoadDocumentMeta,
    LoadListItem,
    LoadSummary,
    LoadTimelineEvent,
)


class LoadSummaryOut(BaseModel):
    id: int
    type: str
    booking_number: str
    reference_number: str
    container_number: str
    customer: str
    status: str
    driver_name: str
    truck_assigned: str
    updated_at: datetime | None

    @classmethod
    def from_domain(cls, load: LoadSummary) -> "LoadSummaryOut":
        return cls(**load.__dict__)


class TransitionLoadIn(BaseModel):
    new_status: str
    note: str = ""
    driver: str | None = None
    truck: str | None = None
    override: bool = False
    override_reason: str = ""
    # Phase 10D-4 - see AssignDriverIn's matching fields; same additive,
    # all-optional, no-default-window contract.
    chassis: str | None = None
    driver_id: int | None = None
    planned_starts_at: str | None = None
    planned_ends_at: str | None = None
    appointment_at: str | None = None


class TransitionResultOut(BaseModel):
    ok: bool
    reason: str
    status: str
    closeout_stage: str


class AssignDriverIn(BaseModel):
    driver: str
    truck: str | None = None
    # P1 fix: optional optimistic-concurrency guard. Pass the driver/
    # truck fields exactly as the caller last displayed them (e.g. from
    # LoadListItemOut.driver_name/truck_assigned) - the write is refused
    # with a 409 if either no longer matches what's actually persisted,
    # instead of silently overwriting a concurrent dispatcher's
    # assignment. Omit either (leave None) to skip that specific check -
    # existing callers that don't send them keep today's behavior.
    expected_driver: str | None = None
    expected_truck: str | None = None
    expected_enrollment_id: int | None = None
    expected_enrollment_version: int | None = None
    # Phase 10D-4 (plan Sec2.4c/Sec2.11) - additive, all optional. A caller
    # that omits driver_id gets today's unchanged behavior regardless of
    # any flag. driver_id, when present, MUST come with both window
    # fields - no all-day default (finding #8); application/loads/
    # commands.py::transition_load enforces this, not a Pydantic default.
    driver_id: int | None = None
    planned_starts_at: str | None = None
    planned_ends_at: str | None = None
    appointment_at: str | None = None
    chassis: str | None = None


class CreateLoadIn(BaseModel):
    approved_fields: dict[str, Any]


class CreateLoadOut(BaseModel):
    ok: bool
    load_id: int | None
    review_status: str = ""


class UpdateLoadIn(BaseModel):
    load_id: int
    approved_fields: dict[str, Any]
    fill_blank_only: bool = True


class UpdateLoadOut(BaseModel):
    ok: bool
    load_id: int | None
    updated_fields: list[str] = []
    skipped_fields: list[str] = []


# ---------------------------------------------------------------------------
# Phase 8: paginated/filtered/sorted/searched load collection + detail +
# related-resource schemas.
# ---------------------------------------------------------------------------


class LoadListItemOut(BaseModel):
    id: int
    type: str
    booking_number: str
    reference_number: str
    container_number: str
    customer: str
    port: str
    warehouse: str
    status: str
    driver_name: str
    truck_assigned: str
    delivery_need_date: date | None
    document_cutoff: date | None
    invoice_status: str
    driver_pay_status: str
    updated_at: datetime | None

    @classmethod
    def from_domain(cls, item: LoadListItem) -> "LoadListItemOut":
        return cls(**item.__dict__)


class LoadPageOut(PageOut[LoadListItemOut]):
    pass


class LoadDetailOut(BaseModel):
    id: int
    type: str
    load_id: str
    booking_number: str
    reference_number: str
    container_number: str
    customer: str
    port: str
    warehouse: str
    address: str
    document_cutoff: date | None
    delivery_need_date: date | None
    load_date: date | None
    lfd: date | None
    status: str
    driver_name: str
    truck_assigned: str
    chassis: str
    size: str
    billing_notes: str
    dispatcher_notes: str
    invoice_status: str
    driver_pay_status: str
    closeout_stage: str
    steamship_line: str
    vessel_name: str
    terminal: str
    pickup_appointment: datetime | None
    delivery_appointment: datetime | None
    empty_return_location: str
    empty_return_date: date | None
    parent_booking_key: str
    container_sequence: int | None
    container_total: int | None
    created_at: datetime | None
    updated_at: datetime | None

    @classmethod
    def from_domain(cls, detail: LoadDetail) -> "LoadDetailOut":
        return cls(**detail.__dict__)


class LoadTimelineEventOut(BaseModel):
    event_type: str
    title: str
    details: str
    actor: str
    created_at: datetime | None

    @classmethod
    def from_domain(cls, event: LoadTimelineEvent) -> "LoadTimelineEventOut":
        return cls(**event.__dict__)


class LoadTimelinePageOut(PageOut[LoadTimelineEventOut]):
    pass


class LoadCommunicationOut(BaseModel):
    id: int
    message_type: str
    direction: str
    recipient: str
    message_body: str
    sent_by: str
    provider: str
    delivery_status: str
    provider_message_id: str
    created_at: datetime | None

    @classmethod
    def from_domain(cls, comm: LoadCommunication) -> "LoadCommunicationOut":
        return cls(**comm.__dict__)


class LoadCommunicationPageOut(PageOut[LoadCommunicationOut]):
    pass


class OperationalStagesOut(BaseModel):
    """Phase 10B: the Dispatch Board's column set for a given
    service_flow - see application/loads/queries.py::get_operational_stages."""

    stages: list[str]


class LoadDocumentMetaOut(BaseModel):
    """Deliberately excludes file_path - never a raw storage path in an
    API response (STEP 12)."""

    id: int
    document_type: str
    filename: str
    source: str
    status: str
    created_at: datetime | None

    @classmethod
    def from_domain(cls, doc: LoadDocumentMeta) -> "LoadDocumentMetaOut":
        return cls(**doc.__dict__)


# ---------------------------------------------------------------------------
# Phase 10C: Load Workspace - thin wrappers over the existing, already
# authorization-gated application/loads/commands.py and application/
# documents/commands.py and application/dispatch/commands.py::
# log_dispatch_communication functions. No command logic lives here or
# in api/routers/loads.py - every endpoint below only translates HTTP
# <-> the existing command's own parameters/result shape.
# ---------------------------------------------------------------------------


class UpdateLoadFieldsIn(BaseModel):
    updates: dict[str, Any]
    # P1 fix: optional optimistic-concurrency guard - pass the load's
    # updated_at exactly as last displayed (LoadDetailOut.updated_at).
    # update_row_fields() already supports this as a WHERE-clause check
    # under its own write, atomic with the write itself; a mismatch
    # raises ConflictError (409), never a silent overwrite. Omit to skip
    # the check (existing non-Next.js callers keep today's behavior).
    expected_updated_at: datetime | None = None


class SaveLoadNoteIn(BaseModel):
    note: str
    expected_updated_at: datetime | None = None


class LoadNoteOnlyIn(BaseModel):
    """Shared body shape for the three status quick-actions - each takes
    an optional note, same as application/loads/commands.py's
    mark_load_missing_info/verify_load_booking/cancel_load."""

    note: str = ""


class LoadCommandResultOut(BaseModel):
    ok: bool
    load_id: int
    status: str = ""
    reason: str = ""


class LogCommunicationIn(BaseModel):
    message_type: str
    direction: str
    recipient: str = ""
    message_body: str


class LogCommunicationOut(BaseModel):
    ok: bool


class DocumentUploadOut(BaseModel):
    """`status` is always "pending" at response time - the outbox
    processor flips it to "available"/"failed" asynchronously (see
    application/documents/commands.py::attach_load_document's own
    docstring); the client learns the final state via GET
    /loads/{id}/documents after the realtime document.available/
    document.failed invalidation, not from this response."""

    ok: bool
    document_id: int
    status: str = "pending"
