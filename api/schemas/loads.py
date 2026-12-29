from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel

from api.schemas.identifiers import BigIntIdIn, BigIntIdOut
from api.schemas.versions import RevisionIn, RevisionOut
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
    id: BigIntIdOut
    type: str
    booking_number: str
    reference_number: str
    container_number: str
    customer: str
    status: str
    driver_name: str
    truck_assigned: str
    updated_at: datetime | None  # audit timestamp only
    # M-02: the version a client sends back as expected_row_revision.
    row_revision: RevisionOut | None = None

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
    # LC-01B.2 / M-02 mandatory contract: the status and row revision the
    # operator saw when they opened the transition control. Stale -> 409,
    # nothing written.
    expected_status: str
    expected_row_revision: RevisionIn


class TransitionResultOut(BaseModel):
    ok: bool
    reason: str
    status: str
    closeout_stage: str
    row_revision: RevisionOut | None = None  # M-02: the load's row revision after this write


class AssignDriverIn(BaseModel):
    driver: str
    truck: str | None = None
    # LC-01B.2 mandatory contract: the driver and truck exactly as the
    # assignment dialog showed them when it opened (empty string for
    # unassigned), plus the load's row revision then. Any mismatch -> 409
    # with nothing written; missing -> 422.
    expected_driver: str
    expected_truck: str
    expected_row_revision: RevisionIn


class CreateLoadIn(BaseModel):
    approved_fields: dict[str, Any]


class CreateLoadOut(BaseModel):
    ok: bool
    load_id: BigIntIdOut | None
    review_status: str = ""


class UpdateLoadIn(BaseModel):
    load_id: BigIntIdIn
    approved_fields: dict[str, Any]
    fill_blank_only: bool = True
    # P2-03: both revisions - the work item's as the operator opened it and
    # the target load's as they selected it.
    expected_row_revision: RevisionIn
    expected_load_row_revision: RevisionIn


class UpdateLoadOut(BaseModel):
    ok: bool
    load_id: BigIntIdOut | None
    updated_fields: list[str] = []
    skipped_fields: list[str] = []
    # LC-01B.2-R2-CLOSURE, R2-P2-03: revisions as this update left them -
    # the work item always advances; the load only when a field was written.
    work_item_row_revision: RevisionOut
    load_row_revision: RevisionOut


# ---------------------------------------------------------------------------
# Phase 8: paginated/filtered/sorted/searched load collection + detail +
# related-resource schemas.
# ---------------------------------------------------------------------------


class LoadListItemOut(BaseModel):
    id: BigIntIdOut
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
    updated_at: datetime | None  # audit timestamp only
    # M-02: the version a client sends back as expected_row_revision.
    row_revision: RevisionOut | None = None

    @classmethod
    def from_domain(cls, item: LoadListItem) -> "LoadListItemOut":
        return cls(**item.__dict__)


class LoadPageOut(PageOut[LoadListItemOut]):
    pass


class LoadDetailOut(BaseModel):
    id: BigIntIdOut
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
    updated_at: datetime | None  # audit timestamp only
    # M-02: the version a client sends back as expected_row_revision.
    row_revision: RevisionOut | None = None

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
    id: BigIntIdOut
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

    id: BigIntIdOut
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
    # M-02 mandatory: the load's row_revision exactly as returned when
    # editing began (LoadDetailOut.row_revision). update_row_fields() applies
    # it as a WHERE-clause guard on the write itself; a mismatch is a 409
    # with nothing written, never a silent overwrite.
    expected_row_revision: RevisionIn


class SaveLoadNoteIn(BaseModel):
    note: str
    expected_row_revision: RevisionIn


class LoadNoteOnlyIn(BaseModel):
    """Shared body shape for the three status quick-actions - each takes
    an optional note, same as application/loads/commands.py's
    mark_load_missing_info/verify_load_booking/cancel_load - and, since
    LC-01B.2 / M-02, the load's row revision as the operator opened it."""

    note: str = ""
    expected_row_revision: RevisionIn


class LoadCommandResultOut(BaseModel):
    ok: bool
    load_id: BigIntIdOut
    status: str = ""
    reason: str = ""
    row_revision: RevisionOut | None = None  # M-02: the load's row revision after this write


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
    document_id: BigIntIdOut
    status: str = "pending"
