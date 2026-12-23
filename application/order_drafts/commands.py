from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from application.auth.models import AuthenticatedActor
from application.auth.current import authorizer
from application.auth.permissions import Permission, require_permission
from application.common.versions import DRAFT_CHANGED, require_version
from application.exceptions import NotFoundError, StaleVersionError, ValidationError
from repositories import work_item_repo


@dataclass(frozen=True)
class UpdateDraftResult:
    ok: bool
    conversation_key: str
    updated_fields: list[str]
    updated_at: Any = None  # LC-01B.2: the draft's version token after this write


def update_order_draft(
    conversation_key: str, fields: dict[str, Any], *, actor: AuthenticatedActor, expected_updated_at: Any
) -> UpdateDraftResult:
    """Apply a dispatcher-submitted draft edit. Single transaction, one
    whitelisted UPDATE - see repositories.work_item_repo.
    DRAFT_EDITABLE_COLUMNS for why this doesn't need the automated-parser
    merge/precedence logic the email-ingestion path uses.

    Requires Permission.WORK_ITEM_MANAGE before doing anything else - an
    unauthorized actor triggers zero reads/writes (Stage 2 closure pass)."""
    require_permission(actor, Permission.WORK_ITEM_MANAGE)

    if not str(conversation_key or "").strip():
        raise ValidationError("conversation_key is required to update a draft.")

    updated_fields = [k for k in fields if k in work_item_repo.DRAFT_EDITABLE_COLUMNS]
    if not updated_fields:
        raise ValidationError(
            f"No editable draft fields supplied. Editable fields: {sorted(work_item_repo.DRAFT_EDITABLE_COLUMNS)}"
        )

    # LC-01B.2: the draft's version as the operator opened it, applied as a
    # guard on the write itself inside its transaction.
    require_version(expected_updated_at, subject="this order draft")
    outcome, new_version = work_item_repo.update_order_draft_fields(
        conversation_key, fields, authorize=authorizer(actor, Permission.WORK_ITEM_MANAGE),  # LC-01B.1
        expected_updated_at=expected_updated_at,
    )
    if outcome == "missing":
        raise NotFoundError(f"No order draft found for conversation_key={conversation_key!r}.")
    if outcome == "stale":
        raise StaleVersionError(DRAFT_CHANGED)

    return UpdateDraftResult(
        ok=True, conversation_key=conversation_key, updated_fields=updated_fields, updated_at=new_version
    )
