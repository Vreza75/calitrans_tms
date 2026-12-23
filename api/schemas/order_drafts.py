from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from api.schemas.versions import VersionTokenIn

from application.order_drafts.models import OrderDraftSummary


class OrderDraftOut(BaseModel):
    exists: bool
    draft_status: str | None = None
    booking_number: str | None = None
    container_number: str | None = None
    container_qty: int | None = None
    service_flow: str | None = None
    updated_at: datetime | None = None  # LC-01B.2: version token for update_order_draft

    @classmethod
    def from_domain(cls, draft: OrderDraftSummary) -> "OrderDraftOut":
        return cls(**draft.__dict__)


class UpdateOrderDraftIn(BaseModel):
    fields: dict[str, Any]
    # LC-01B.2: the draft's updated_at as the operator opened it.
    expected_updated_at: VersionTokenIn


class UpdateOrderDraftOut(BaseModel):
    ok: bool
    conversation_key: str
    updated_fields: list[str]
    updated_at: datetime | None = None
