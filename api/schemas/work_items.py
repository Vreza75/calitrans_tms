from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, model_validator
from pydantic_core import PydanticCustomError

from api.schemas.identifiers import BigIntIdIn, BigIntIdOut
from api.schemas.versions import RevisionIn, RevisionOut

from application.work_items.models import WorkItemDetail, WorkItemPage, WorkItemSummary

# Codex finding: WorkItemDetailOut exposed the full persisted parsed_data
# dict, including internal reconciliation keys (_operations_attachments,
# _email_sync, _hybrid_document_parser, _field_candidates, _confidence,
# parser stack traces under _candidate_conflicts, etc.) that were never
# meant to leave the server. Only these operational fields are allowlisted
# into the API response - everything else in parsed_data is dropped.
ALLOWED_PARSED_DATA_FIELDS = {
    "Customer",
    "TYPE",
    "Booking Number",
    "Reference Number",
    "Container Number",
    "Container Qty",
    "Size",
    "Port",
    "Terminal",
    "Warehouse",
    "Address",
    "Delivery Need Date",
    "Document Cutoff",
    "LFD",
    "Port PIN",
    "Dispatcher Notes",
}


def _sanitize_parsed_data(parsed_data: dict) -> dict:
    return {key: value for key, value in (parsed_data or {}).items() if key in ALLOWED_PARSED_DATA_FIELDS}


class WorkItemSummaryOut(BaseModel):
    id: BigIntIdOut
    created_at: datetime | None
    source_received_at: datetime | None
    source_subject: str
    source_sender: str
    email_direction: str
    request_type: str
    work_queue: str
    department_lane: str
    review_status: str
    confidence_score: int
    matched_load_id: BigIntIdOut | None
    conversation_key: str
    case_id: BigIntIdOut | None
    customer: str
    booking_number: str
    container_number: str
    reference_number: str
    service_flow: str
    attachment_count: int
    row_revision: RevisionOut | None = None  # M-02

    @classmethod
    def from_domain(cls, item: WorkItemSummary) -> "WorkItemSummaryOut":
        return cls(**item.__dict__)


class SortMetaOut(BaseModel):
    sort_by: str
    sort_direction: str


class FilterMetaOut(BaseModel):
    queue: str | None = None
    service_flow: str | None = None
    customer: str | None = None
    search: str | None = None
    subject: str | None = None
    status: str | None = None
    attachment_status: str | None = None


class WorkItemPageOut(BaseModel):
    items: list[WorkItemSummaryOut]
    page: int
    page_size: int
    total_items: int
    total_pages: int
    sort: SortMetaOut
    filters: FilterMetaOut

    @classmethod
    def from_domain(cls, page: WorkItemPage) -> "WorkItemPageOut":
        return cls(
            items=[WorkItemSummaryOut.from_domain(item) for item in page.items],
            page=page.page,
            page_size=page.page_size,
            total_items=page.total_items,
            total_pages=page.total_pages,
            sort=SortMetaOut(sort_by=page.sort.sort_by, sort_direction=page.sort.sort_direction),
            filters=FilterMetaOut(**page.filters.__dict__),
        )


class QueueCountOut(BaseModel):
    queue: str
    count: int


class WorkItemQueueCountsOut(BaseModel):
    counts: list[QueueCountOut]


class AttachmentMetaOut(BaseModel):
    """Deliberately excludes file_path - see application/work_items/models.py
    AttachmentMeta.attachment_ref for why."""

    filename: str
    content_type: str
    is_pdf: bool
    attachment_ref: str
    source_work_item_id: BigIntIdOut | None = None
    source_message_id: str = ""
    source_subject: str = ""
    source_received_at: str = ""


class AttachmentSummaryOut(BaseModel):
    current: list[AttachmentMetaOut]
    prior: list[AttachmentMetaOut]

    @classmethod
    def from_domain(cls, summary) -> "AttachmentSummaryOut":
        def _meta(item):
            data = dict(item.__dict__)
            data.pop("file_path", None)
            data.pop("content_sha256", None)
            return AttachmentMetaOut(**data)

        return cls(
            current=[_meta(item) for item in summary.current],
            prior=[_meta(item) for item in summary.prior],
        )


class CommunicationSummaryOut(BaseModel):
    message_count: int
    last_message_at: datetime | None


class OrderDraftSummaryOut(BaseModel):
    exists: bool
    draft_status: str | None = None
    booking_number: str | None = None
    container_number: str | None = None
    container_qty: int | None = None
    service_flow: str | None = None
    updated_at: datetime | None = None  # audit timestamp only
    row_revision: RevisionOut | None = None  # M-02: expected_row_revision for PUT /draft


class WorkItemDetailOut(BaseModel):
    id: BigIntIdOut
    source_sender: str
    source_subject: str
    source_received_at: datetime | None
    original_email_body: str
    parsed_data: dict[str, Any]
    request_type: str
    matched_load_id: BigIntIdOut | None
    conversation_key: str
    review_status: str
    confidence_score: int
    attachments: AttachmentSummaryOut
    communication_summary: CommunicationSummaryOut
    order_draft: OrderDraftSummaryOut
    allowed_actions: list[str]
    # M-02: the work item's row revision; close, link and update-load send it
    # back as expected_row_revision (P2-03).
    row_revision: RevisionOut | None = None

    @classmethod
    def from_domain(cls, detail: WorkItemDetail) -> "WorkItemDetailOut":
        return cls(
            id=detail.id,
            source_sender=detail.source_sender,
            source_subject=detail.source_subject,
            source_received_at=detail.source_received_at,
            original_email_body=detail.original_email_body,
            parsed_data=_sanitize_parsed_data(detail.parsed_data),
            request_type=detail.request_type,
            matched_load_id=detail.matched_load_id,
            conversation_key=detail.conversation_key,
            review_status=detail.review_status,
            confidence_score=detail.confidence_score,
            attachments=AttachmentSummaryOut.from_domain(detail.attachments),
            communication_summary=CommunicationSummaryOut(**detail.communication_summary.__dict__),
            order_draft=OrderDraftSummaryOut(**detail.order_draft.__dict__),
            allowed_actions=detail.allowed_actions,
            row_revision=detail.row_revision,
        )


class CloseWorkItemIn(BaseModel):
    reason: str = ""
    # M-02: the work item's row revision as the operator opened it (replaces
    # the review_status comparison, which a status round trip defeats).
    expected_row_revision: RevisionIn


class LinkLoadIn(BaseModel):
    load_id: BigIntIdIn
    # P2-03: both revisions - the work item's as the operator opened it and
    # the target load's as they selected it.
    expected_row_revision: RevisionIn
    expected_load_row_revision: RevisionIn


class ConfirmCustomerIn(BaseModel):
    """A protected selection from the customer-confirmation read model, all
    fields required (EI-1A-WEB-01-FINAL-CLOSURE; there is no name-only
    confirmation): the record's exact id, its name exactly as presented,
    and the confirmation revision and evidence fingerprint the operator
    saw. The command confirms only that record, only if `customer` is still
    its exact name, and only if nothing changed since it was read."""

    customer: str = Field(min_length=1)
    customer_id: BigIntIdIn
    expected_revision: BigIntIdIn
    expected_evidence_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _revision_not_negative(self) -> "ConfirmCustomerIn":
        # PydanticCustomError carries no exception object in its context, so
        # the 422 envelope can serialize it.
        if self.expected_revision < 0:
            raise PydanticCustomError("revision_negative", "expected_revision must not be negative.")
        return self


class ConfirmCustomerOut(BaseModel):
    ok: bool
    work_item_id: BigIntIdOut
    customer: str
    evidence_status: str
    confirmation_id: BigIntIdOut  # dispatcher_actions.id (bigserial)
    customer_id: BigIntIdOut | None = None  # the confirmed customers.id
    recorded: bool = True  # False: an identical retry returned the existing confirmation


class ConfirmationCandidateOut(BaseModel):
    customer_id: BigIntIdOut  # customers.id (bigserial)
    company_name: str
    suggested: bool
    selectable: bool


class RecordedConfirmationOut(BaseModel):
    confirmation_id: BigIntIdOut  # dispatcher_actions.id (bigserial)
    customer_id: BigIntIdOut | None
    customer: str
    actor: str
    confirmed_at: datetime | None
    current: bool


class CustomerConfirmationStateOut(BaseModel):
    """EI-1A-WEB-01 read model. state: verified, confirmed,
    needs_confirmation, stale, blocked or not_applicable; reason is the
    canonical authority basis. Hints only: confirm-customer re-decides."""

    work_item_id: BigIntIdOut
    applicable: bool
    state: str
    reason: str
    evidence_status: str
    evidence_customer: str
    authorized_customer_id: BigIntIdOut | None
    authorized_customer: str | None
    latest_confirmation: RecordedConfirmationOut | None
    candidates: list[ConfirmationCandidateOut]
    candidates_truncated: bool
    can_confirm: bool
    # Send both back with a selection: the latest confirmation's id ("0"
    # when none) and the evidence fingerprint this state was read against.
    confirmation_revision: BigIntIdOut
    evidence_fingerprint: str

    @classmethod
    def from_domain(cls, state) -> "CustomerConfirmationStateOut":
        data = dict(state.__dict__)
        data["latest_confirmation"] = (
            RecordedConfirmationOut(**state.latest_confirmation.__dict__) if state.latest_confirmation else None
        )
        data["candidates"] = [ConfirmationCandidateOut(**c.__dict__) for c in state.candidates]
        return cls(**data)


class CommandResultOut(BaseModel):
    ok: bool
    work_item_id: BigIntIdOut
    detail: str = ""
    # LC-01B.2-R2-CLOSURE: revisions as the command left them (link and
    # close; link also returns the target load's, which it does not change).
    work_item_row_revision: RevisionOut
    load_row_revision: RevisionOut | None = None
