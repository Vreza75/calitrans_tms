from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from api.schemas.versions import RevisionIn, RevisionOut

from application.order_drafts.models import OrderDraftSummary


class OrderDraftOut(BaseModel):
    exists: bool
    draft_status: str | None = None
    booking_number: str | None = None
    container_number: str | None = None
    container_qty: int | None = None
    service_flow: str | None = None
    updated_at: datetime | None = None  # audit timestamp only
    row_revision: RevisionOut | None = None  # M-02: expected_row_revision for update_order_draft

    @classmethod
    def from_domain(cls, draft: OrderDraftSummary) -> "OrderDraftOut":
        return cls(**draft.__dict__)


class UpdateOrderDraftIn(BaseModel):
    fields: dict[str, Any]
    # M-02: the draft's row_revision as the operator opened it.
    expected_row_revision: RevisionIn


class UpdateOrderDraftOut(BaseModel):
    ok: bool
    conversation_key: str
    updated_fields: list[str]
    row_revision: RevisionOut | None = None
