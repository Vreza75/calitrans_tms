from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text

from db_client import transaction
from repositories import inbox_repo, work_item_repo

from application.auth.models import AuthenticatedActor
from application.auth.current import authorize_current
from application.auth.permissions import Permission, require_permission
from application.common.versions import (
    WORK_ITEM_CHANGED,
    lock_load_at_version,
    require_expected,
    require_version,
    row_lock,
)
from application.exceptions import NotFoundError, StaleVersionError


@dataclass(frozen=True)
class CommandResult:
    ok: bool
    work_item_id: int
    detail: str = ""


def _require_work_item(conn, work_item_id: int, *, lock: bool = False) -> dict:

    row = conn.execute(
        text("select id, case_id, review_status from order_intake where id = :id" + (row_lock(conn) if lock else "")),
        {"id": int(work_item_id)},
    ).mappings().first()
    if row is None:
        raise NotFoundError(f"Work item {work_item_id} not found.")
    return dict(row)


def close_work_item(
    work_item_id: int, *, actor: AuthenticatedActor, expected_review_status: str | None, reason: str = ""
) -> CommandResult:
    """Mark a work item Closed. Single transaction: the status write and
    its case-history audit row (when the item belongs to a case) commit or
    roll back together.

    Requires Permission.WORK_ITEM_MANAGE before doing anything else - an
    unauthorized actor triggers zero reads/writes (Stage 2 closure pass).
    The real actor identity (actor.actor) is recorded on the case-history
    audit row, not a hardcoded placeholder.

    `expected_review_status` is mandatory (LC-01B.2): the work item's status
    as the operator opened it, compared under the row lock; a different
    current status is a ConflictError (409) with nothing written."""
    require_permission(actor, Permission.WORK_ITEM_MANAGE)
    expected_review_status = require_expected(
        expected_review_status, field="expected_review_status", subject="this work item's status"
    )

    with transaction() as conn:
        authorize_current(conn, actor, Permission.WORK_ITEM_MANAGE)  # LC-01B.1
        record = _require_work_item(conn, work_item_id, lock=True)
        if str(record.get("review_status") or "").strip() != expected_review_status.strip():
            raise StaleVersionError(WORK_ITEM_CHANGED)
        work_item_repo.update_review_status(work_item_id, "Closed", conn=conn)

        if record.get("case_id"):
            work_item_repo.insert_case_event(
                case_id=int(record["case_id"]),
                event_type="work_item_closed",
                title=f"Work item #{work_item_id} closed.",
                details=reason,
                actor=actor.actor,
                conn=conn,
            )

        # Phase 9 STEP 10: inbox.review_status_changed, in the same
        # transaction as the status write. Time-bucketed idempotency key
        # (a double-click "Close" retry collapses to one event) rather
        # than a flat key - unlike inbox.received's insert-based dedup,
        # update_review_status has no ON CONFLICT to lean on for free.
        from realtime.events import publish_event, time_bucketed_key

        publish_event(
            conn=conn,
            event_type="inbox.review_status_changed",
            aggregate_type="order_intake_item",
            aggregate_id=str(work_item_id),
            idempotency_key=time_bucketed_key("inbox.review_status_changed", str(work_item_id), "Closed"),
            actor=actor.actor,
            metadata={"review_status": "Closed"},
        )

    return CommandResult(ok=True, work_item_id=int(work_item_id), detail="Closed")


def link_work_item_to_load(
    work_item_id: int, load_id: int, *, actor: AuthenticatedActor, expected_updated_at
) -> CommandResult:
    """Attach a work item to an existing load. Single transaction: the
    order_intake link and its case-history audit row commit or roll back
    together (Phase 1 rule: never a load link without the matching audit
    trail, and vice versa).

    Requires Permission.WORK_ITEM_MANAGE before doing anything else - an
    unauthorized actor triggers zero reads/writes (Stage 2 closure pass).

    `expected_updated_at` is mandatory (LC-01B.2): the target load's version
    as the operator selected it. Checked inside this transaction under a
    share lock on the load, taken after the email guard so EI-1A's lock
    order holds (intake row, customer master, then load row); stale ->
    ConflictError (409), missing -> NotFoundError, nothing written either
    way."""
    require_permission(actor, Permission.WORK_ITEM_MANAGE)
    require_version(expected_updated_at)

    with transaction() as conn:
        authorize_current(conn, actor, Permission.WORK_ITEM_MANAGE)  # LC-01B.1
        record = _require_work_item(conn, work_item_id)
        # Unlocked existence check first (unchanged precedence: an unknown
        # load is 404 before any customer-authority decision).
        if conn.execute(text("select 1 from loads where id = :id"), {"id": int(load_id)}).first() is None:
            raise NotFoundError(f"Load {load_id} not found.")

        from application.work_items.email_matching import require_email_load_match

        require_email_load_match(conn, work_item_id, load_id=load_id)
        lock_load_at_version(conn, load_id, expected_updated_at, share=True)
        work_item_repo.link_to_load(work_item_id, load_id, conn=conn)

        if record.get("case_id"):
            work_item_repo.insert_case_event(
                case_id=int(record["case_id"]),
                event_type="work_item_linked_to_load",
                title=f"Work item #{work_item_id} linked to load {load_id}.",
                actor=actor.actor,
                conn=conn,
            )

    return CommandResult(ok=True, work_item_id=int(work_item_id), detail=f"Linked to load {load_id}")
