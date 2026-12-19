# repositories/outbox_repo.py

from __future__ import annotations

"""Phase 6: transactional outbox persistence. See
database/outbox_migration.sql for the outbox_events table this module
reads/writes.

Framework-neutral: no Streamlit import, no rendering, no session state -
callable from application commands (Streamlit + API) and from the
standalone processor (scripts/process_outbox.py) alike.

Two distinct call shapes, deliberately:
  - enqueue_outbox_event(conn=...) - conn is REQUIRED. Must be the same
    connection/transaction as the business-state write it accompanies
    (db_client.transaction()) - this function never opens or commits its
    own transaction. Calling it outside a caller-managed transaction is a
    programming error, not a convenience default.
  - claim_next_pending / mark_delivered / mark_retry / mark_failed -
    conn is REQUIRED too, but each of these is its own short-lived
    transaction (see services/outbox_processor.py) - the processor must
    not hold a transaction open across the external network call, only
    around the claim and around the terminal status write.
"""

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection


def enqueue_outbox_event(
    *,
    conn: Connection,
    event_type: str,
    aggregate_type: str,
    aggregate_id: str,
    payload: dict[str, Any],
    idempotency_key: str,
    actor: str | None = None,
) -> None:
    """Insert one outbox row using the caller's open transaction.

    ON CONFLICT (idempotency_key) DO NOTHING: enqueueing the same logical
    event twice (e.g. a command retried after a network timeout, resubmitting
    identical content) is a no-op, not a duplicate row - see each command's
    idempotency-key construction for what "same logical event" means for
    that event type."""
    conn.execute(
        text(
            """
            insert into outbox_events
                (event_type, aggregate_type, aggregate_id, payload, idempotency_key, actor)
            values
                (:event_type, :aggregate_type, :aggregate_id, cast(:payload as jsonb), :idempotency_key, :actor)
            on conflict (idempotency_key) do nothing
            """
        ),
        {
            "event_type": event_type,
            "aggregate_type": aggregate_type,
            "aggregate_id": str(aggregate_id),
            "payload": json.dumps(payload, default=str),
            "idempotency_key": idempotency_key,
            "actor": actor,
        },
    )


def claim_next_pending(
    conn: Connection,
    *,
    only_event_types: tuple[str, ...] = (),
    exclude_event_types: tuple[str, ...] = (),
    owned_by: str | None = None,
    local_references_only: bool = False,
) -> dict[str, Any] | None:
    """Atomically claim one pending, due event and mark it 'processing' -
    caller must commit this short transaction immediately (see
    services/outbox_processor.py's claim step) before performing the
    external side effect, so no transaction sits open across a network
    call.

    FOR UPDATE SKIP LOCKED (PostgreSQL-only - not supported by SQLite,
    which unit tests use for everything else in this module) lets
    multiple worker processes poll the same table concurrently: each
    claims a different row instead of blocking on or double-claiming the
    same one. A crashed worker that claimed a row but never marked it
    delivered/retry/failed leaves that row 'processing' forever unless
    something recovers it - see reclaim_stuck_processing below.

    only_event_types / exclude_event_types restrict which event types may
    be claimed; owned_by additionally requires payload.storage_owner to
    equal it (DOC-FINALIZE-01: host-local events belong to the storage
    root that staged their files - see services/outbox_processor.py::
    HOST_LOCAL_EVENT_TYPES); local_references_only skips events whose
    payload.final_storage_key is a remote "supabase:" reference. All
    filters sit inside the locked subquery,
    so they are rechecked on the row actually claimed.

    The returned claimed_at and attempt_count are the claim's token for
    mark_delivered / mark_retry / mark_skipped / mark_failed."""
    filters = ""
    params: dict[str, Any] = {}
    if only_event_types:
        filters += " and event_type = any(:only_event_types)"
        params["only_event_types"] = list(only_event_types)
    if exclude_event_types:
        filters += " and event_type <> all(:exclude_event_types)"
        params["exclude_event_types"] = list(exclude_event_types)
    if owned_by is not None:
        filters += " and payload->>'storage_owner' = :owned_by"
        params["owned_by"] = owned_by
    if local_references_only:
        # ATTACH-DURABILITY-01: skip events whose file goes to remote
        # (supabase:) storage - see outbox_processor.process_host_local_pending.
        filters += " and coalesce(payload->>'final_storage_key', '') not like 'supabase:%'"
    return _claim(
        conn,
        f"""
        select id from outbox_events
        where status = 'pending' and available_at <= now(){filters}
        order by id
        for update skip locked
        limit 1
        """,
        params,
    )


def claim_pending_by_key(conn: Connection, idempotency_key: str, *, owned_by: str) -> dict[str, Any] | None:
    """Claim one specific pending event by its idempotency key, only if its
    payload.storage_owner equals owned_by - the host that enqueued it
    processes it immediately (DOC-FINALIZE-01). owned_by is required, so
    an event with no owner, or another owner, is never claimed here.
    Returns None if it is not 'pending', not owned_by this owner, or is
    locked by another claimer."""
    return _claim(
        conn,
        """
        select id from outbox_events
        where idempotency_key = :idempotency_key and status = 'pending'
          and payload->>'storage_owner' = :owned_by
        for update skip locked
        """,
        {"idempotency_key": idempotency_key, "owned_by": owned_by},
    )


def _claim(conn: Connection, locked_selection: str, params: dict[str, Any]) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            f"""
            update outbox_events
            set status = 'processing', claimed_at = now()
            where id = ({locked_selection})
            returning id, event_type, aggregate_type, aggregate_id, payload, attempt_count, actor, claimed_at
            """
        ),
        params,
    ).mappings().first()
    return dict(row) if row is not None else None


def reclaim_stuck_processing(conn: Connection, *, older_than: timedelta) -> int:
    """Recover events stuck in 'processing' because the worker that
    claimed them crashed or was killed before recording a result - resets
    them to 'pending' so a future claim can retry.

    Uses claimed_at, not created_at: a row can sit 'pending' for a long
    time across earlier retries before this particular claim happens, so
    created_at is already stale by the time this claim needs bounding -
    using it would reclaim a row that was claimed a second ago just
    because it was originally created hours ago.

    Called automatically by services.outbox_processor.process_pending at
    the start of every run (see RECLAIM_STALE_AFTER there) - a crashed
    worker's claimed-but-unprocessed event self-heals on the next
    periodic run without requiring an operator to remember a flag. Also
    callable directly/via `scripts/process_outbox.py
    --reclaim-stuck-minutes` for an operator who wants a different
    threshold than the built-in default right now."""
    result = conn.execute(
        text(
            """
            update outbox_events
            set status = 'pending', claimed_at = null
            where status = 'processing' and claimed_at < :cutoff
            """
        ),
        # Timezone-aware: a naive UTC value would be read in the session's
        # TimeZone, so outside UTC every in-flight row looked stale.
        {"cutoff": datetime.now(timezone.utc) - older_than},
    )
    return result.rowcount or 0


# DOC-FINALIZE-01-P2: every result write is fenced by the claim's token
# (as returned by claim_next_pending / claim_pending_by_key), the same
# approach as repositories/worker_job_repo.py (TMS-WORKER-FIX-01). A stale
# attempt - one whose claim was reclaimed and re-claimed, or already
# resolved - matches no row, writes nothing and gets False, so its caller
# must skip any projection of that result.
_CLAIM_FENCE = "id = :id and status = 'processing' and claimed_at = :claimed_at and attempt_count = :attempt_count"


def _fenced_update(conn: Connection, assignments: str, params: dict[str, Any]) -> bool:
    result = conn.execute(text(f"update outbox_events set {assignments} where {_CLAIM_FENCE}"), params)
    return (result.rowcount or 0) == 1


def mark_delivered(
    conn: Connection,
    event_id: int,
    *,
    claimed_at: datetime,
    attempt_count: int,
    provider_message_id: str | None = None,
) -> bool:
    return _fenced_update(
        conn,
        "status = 'delivered', processed_at = now(), claimed_at = null, last_error = null",
        {"id": event_id, "claimed_at": claimed_at, "attempt_count": attempt_count},
    )


def mark_retry(
    conn: Connection, event_id: int, *, claimed_at: datetime, attempt_count: int, error: str, delay: timedelta
) -> bool:
    """Push the event back to 'pending' with a future available_at and an
    incremented attempt_count - the next claim (by this worker or another)
    picks it up once the delay elapses. Fenced (see _CLAIM_FENCE). Error
    text passed through utils.error_sanitizer by the processor before it
    reaches this function - this module does not sanitize, it just
    persists."""
    return _fenced_update(
        conn,
        "status = 'pending', attempt_count = attempt_count + 1, "
        "available_at = now() + make_interval(secs => :delay_seconds), claimed_at = null, last_error = :error",
        {
            "id": event_id,
            "claimed_at": claimed_at,
            "attempt_count": attempt_count,
            "delay_seconds": delay.total_seconds(),
            "error": error,
        },
    )


def mark_skipped(conn: Connection, event_id: int, *, claimed_at: datetime, attempt_count: int, reason: str) -> bool:
    """Terminal 'skipped' state - the event was deliberately not delivered
    (e.g. SMS globally disabled, see services/outbox_processor.py), not
    attempted-and-failed. Distinct from 'failed': it is not an error, needs
    no operator action, and is never retried by the processor. Crucially,
    because it is terminal (not 'pending'), re-enabling the side effect later
    never causes the processor to pick this event back up - events created
    while the feature was off stay skipped forever. attempt_count is left
    unchanged (no delivery was attempted). `reason` is a fixed internal
    string, not external/provider text. Fenced (see _CLAIM_FENCE)."""
    return _fenced_update(
        conn,
        "status = 'skipped', processed_at = now(), claimed_at = null, last_error = :reason",
        {"id": event_id, "claimed_at": claimed_at, "attempt_count": attempt_count, "reason": reason},
    )


def mark_failed(conn: Connection, event_id: int, *, claimed_at: datetime, attempt_count: int, error: str) -> bool:
    """Terminal state - attempt_count reached the processor's configured
    max. Requires an operator to look at last_error and decide (resend
    manually via retry_event below, or leave it) - the processor never
    retries a 'failed' row on its own. Fenced (see _CLAIM_FENCE)."""
    return _fenced_update(
        conn,
        "status = 'failed', attempt_count = attempt_count + 1, claimed_at = null, last_error = :error",
        {"id": event_id, "claimed_at": claimed_at, "attempt_count": attempt_count, "error": error},
    )


# ---------------------------------------------------------------------------
# Operator recovery tooling - see scripts/process_outbox.py for the CLI
# surface. Every function here takes only an integer id/status/limit, never
# free text that could shape a query - no injection surface from CLI args.
# ---------------------------------------------------------------------------

_EVENT_COLUMNS = (
    "id, event_type, aggregate_type, aggregate_id, status, attempt_count, "
    "available_at, created_at, claimed_at, processed_at, last_error, actor"
)


def list_by_status(conn: Connection, status: str, *, limit: int = 50) -> list[dict[str, Any]]:
    """List events in `status`, most recent first. Deliberately excludes
    `payload` - list output is for a quick operator scan, not for reading
    message content; use get_event for that."""
    rows = conn.execute(
        text(f"select {_EVENT_COLUMNS} from outbox_events where status = :status order by id desc limit :limit"),
        {"status": status, "limit": limit},
    ).mappings().all()
    return [dict(r) for r in rows]


def get_event(conn: Connection, event_id: int) -> dict[str, Any] | None:
    """Full row, including payload - for inspecting one specific event by
    id, not for bulk listing (see list_by_status)."""
    row = conn.execute(
        text(f"select {_EVENT_COLUMNS}, payload from outbox_events where id = :id"), {"id": event_id}
    ).mappings().first()
    return dict(row) if row else None


def retry_event(conn: Connection, event_id: int, *, reset_attempts: bool = False) -> bool:
    """Manually requeue one 'failed' event - an explicit operator action,
    never automatic. Only rows currently 'failed' are eligible (a
    'pending'/'processing' row doesn't need this - it's already going to
    be picked up or is mid-flight). Preserves the row's identity (same id,
    same idempotency_key - never inserts a new row) and, by default,
    its attempt_count (attempt history) - pass reset_attempts=True to also
    zero it (e.g. after fixing a known root cause, so the event gets a
    full fresh set of attempts instead of immediately re-terminaling on
    the next failure). Returns False if no 'failed' row with this id
    existed (no-op, not an error - lets the CLI report "nothing to do")."""
    if reset_attempts:
        sql = (
            "update outbox_events set status='pending', available_at=now(), attempt_count=0, last_error=null "
            "where id=:id and status='failed'"
        )
    else:
        sql = "update outbox_events set status='pending', available_at=now() where id=:id and status='failed'"
    result = conn.execute(text(sql), {"id": event_id})
    return (result.rowcount or 0) > 0


def count_by_status(conn: Connection) -> dict[str, int]:
    """Aggregate queue depth per status - Phase 7 closure addition for a
    minimal operator/health view (application/jobs/queries.py::
    get_worker_runtime_status), mirroring repositories/worker_job_repo.py::
    count_by_status. Statuses with zero rows are absent from the dict."""
    rows = conn.execute(text("select status, count(*) as n from outbox_events group by status")).mappings().all()
    return {row["status"]: int(row["n"]) for row in rows}


def retry_all_failed(conn: Connection, *, reset_attempts: bool = False) -> int:
    """Bulk version of retry_event - requeues every currently-'failed'
    row. Returns the number of rows requeued."""
    if reset_attempts:
        sql = "update outbox_events set status='pending', available_at=now(), attempt_count=0, last_error=null where status='failed'"
    else:
        sql = "update outbox_events set status='pending', available_at=now() where status='failed'"
    result = conn.execute(text(sql))
    return result.rowcount or 0
