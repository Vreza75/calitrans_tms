from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from db_client import transaction
from repositories import inbox_repo, work_item_repo

from application.auth.models import AuthenticatedActor
from application.auth.current import authorize_current
from application.auth.permissions import Permission, require_permission
from application.common.versions import (
    lock_load_at_revision,
    lock_work_item_at_revision,
    require_revision,
    row_lock,
)
from application.exceptions import NotFoundError


@dataclass(frozen=True)
class CommandResult:
    ok: bool
    work_item_id: int
    detail: str = ""
    # LC-01B.2-R2-CLOSURE, R2-P2-03: the revisions the command's transaction
    # left, read under its locks, so a client re-pins to the outcome instead
    # of waiting for a refetch to show a "different" revision.
    work_item_row_revision: int | None = None
    load_row_revision: int | None = None


def _revision(conn, table: str, record_id: int) -> int:
    assert table in ("order_intake", "loads")
    return conn.execute(text(f"select row_revision from {table} where id = :id"), {"id": int(record_id)}).scalar_one()


def _require_work_item(conn, work_item_id: int, *, lock: bool = False) -> dict:

    row = conn.execute(
        text("select id, case_id, review_status from order_intake where id = :id" + (row_lock(conn) if lock else "")),
        {"id": int(work_item_id)},
    ).mappings().first()
    if row is None:
        raise NotFoundError(f"Work item {work_item_id} not found.")
    return dict(row)


def close_work_item(
    work_item_id: int, *, actor: AuthenticatedActor, expected_row_revision: Any, reason: str = ""
) -> CommandResult:
    """Mark a work item Closed. Single transaction: the status write and
    its case-history audit row (when the item belongs to a case) commit or
    roll back together.

    Requires Permission.WORK_ITEM_MANAGE before doing anything else - an
    unauthorized actor triggers zero reads/writes (Stage 2 closure pass).
    The real actor identity (actor.actor) is recorded on the case-history
    audit row, not a hardcoded placeholder.

    `expected_row_revision` is mandatory (M-02): the work item's row
    revision as the operator opened it, compared under the row lock before
    anything is written. It replaces the former review_status comparison,
    which a status round trip (Open -> Attached -> Open) defeated (P2-01).
    Stale -> StaleVersionError (409) with nothing written."""
    require_permission(actor, Permission.WORK_ITEM_MANAGE)
    require_revision(expected_row_revision, subject="this work item")

    with transaction() as conn:
        authorize_current(conn, actor, Permission.WORK_ITEM_MANAGE)  # LC-01B.1
        record = _require_work_item(conn, work_item_id, lock=True)
        lock_work_item_at_revision(conn, work_item_id, expected_row_revision)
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
        item_revision = _revision(conn, "order_intake", work_item_id)

    return CommandResult(ok=True, work_item_id=int(work_item_id), detail="Closed", work_item_row_revision=item_revision)


def link_work_item_to_load(
    work_item_id: int, load_id: int, *, actor: AuthenticatedActor, expected_row_revision: Any,
    expected_load_row_revision: Any,
) -> CommandResult:
    """Attach a work item to an existing load. Single transaction: the
    order_intake link and its case-history audit row commit or roll back
    together (Phase 1 rule: never a load link without the matching audit
    trail, and vice versa).

    Requires Permission.WORK_ITEM_MANAGE before doing anything else - an
    unauthorized actor triggers zero reads/writes (Stage 2 closure pass).

    Both revisions are mandatory (LC-01B.2-P2-CLOSURE, P2-03): the work
    item's `expected_row_revision` as the operator opened it and the target
    load's `expected_load_row_revision` as they selected it. Checked in this
    transaction, in EI-1A's lock order, before anything is written:
    1. the work-item row, locked FOR UPDATE (first in EI-1A's order), so two
       links of one item to different loads serialize and the second is
       stale;
    2. the EI-1A email guard (customer master, then load ownership);
    3. the target load, share-locked.
    Stale -> StaleVersionError (409); missing -> NotFoundError; nothing
    written either way."""
    require_permission(actor, Permission.WORK_ITEM_MANAGE)
    require_revision(expected_row_revision, subject="this work item")
    require_revision(expected_load_row_revision, field="expected_load_row_revision")

    with transaction() as conn:
        authorize_current(conn, actor, Permission.WORK_ITEM_MANAGE)  # LC-01B.1
        record = _require_work_item(conn, work_item_id, lock=True)
        lock_work_item_at_revision(conn, work_item_id, expected_row_revision)
        # Unlocked existence check first (unchanged precedence: an unknown
        # load is 404 before any customer-authority decision).
        if conn.execute(text("select 1 from loads where id = :id"), {"id": int(load_id)}).first() is None:
            raise NotFoundError(f"Load {load_id} not found.")

        from application.work_items.email_matching import require_email_load_match

        require_email_load_match(conn, work_item_id, load_id=load_id)
        lock_load_at_revision(conn, load_id, expected_load_row_revision, share=True,
                              field="expected_load_row_revision")
        work_item_repo.link_to_load(work_item_id, load_id, conn=conn)

        if record.get("case_id"):
            work_item_repo.insert_case_event(
                case_id=int(record["case_id"]),
                event_type="work_item_linked_to_load",
                title=f"Work item #{work_item_id} linked to load {load_id}.",
                actor=actor.actor,
                conn=conn,
            )
        item_revision = _revision(conn, "order_intake", work_item_id)
        load_revision = _revision(conn, "loads", load_id)  # share-locked: unchanged by the link

    return CommandResult(
        ok=True, work_item_id=int(work_item_id), detail=f"Linked to load {load_id}",
        work_item_row_revision=item_revision, load_row_revision=load_revision,
    )
