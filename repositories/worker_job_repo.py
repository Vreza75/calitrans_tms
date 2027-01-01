# repositories/worker_job_repo.py

from __future__ import annotations

"""Phase 7: durable worker job queue persistence. See
database/worker_jobs_migration.sql for the worker_jobs table this module
reads/writes.

Framework-neutral: no Streamlit import, no rendering, no session state -
callable from application commands (Streamlit + API) and from the
standalone worker runtime (workers/processor.py, scripts/
process_worker_jobs.py) alike.

Distinct from repositories/outbox_repo.py: outbox_events represents "a
business transaction committed; an external side effect must happen"
(SMS, future email/Motive/webhooks). worker_jobs represents "internal
asynchronous work must be performed" (mailbox sync, message processing) -
no external provider, no business transaction necessarily preceding it.
Same proven schema/lifecycle shape as outbox_repo.py (claim/retry/
backoff/reclaim), deliberately kept as a separate table/module rather
than overloading outbox_events for both concepts.

Two distinct call shapes, deliberately (same split as outbox_repo.py):
  - enqueue_job(conn=...) - conn is REQUIRED. If enqueued alongside a
    business-state write, must be the same connection/transaction (see
    application/inbox/commands.py::request_inbox_sync) - this function
    never opens or commits its own transaction.
  - claim_next_job / mark_completed / mark_retry / mark_failed - conn is
    REQUIRED too, but each of these is its own short-lived transaction
    (see workers/processor.py) - the worker must not hold a transaction
    open across the actual job work (email fetch, parsing, AI calls),
    only around the claim and around the terminal status write.
"""

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection


def enqueue_job(
    *,
    conn: Connection,
    job_type: str,
    aggregate_type: str,
    aggregate_id: str,
    payload: dict[str, Any],
    idempotency_key: str,
    actor: str | None = None,
) -> int:
    """Insert one worker_jobs row using the caller's open transaction.
    Returns the job's id - either the freshly inserted row's, or the
    already-existing row's if this idempotency_key was already enqueued
    (see below). A caller like application/inbox/commands.py::
    request_inbox_sync needs this id back to report which job a sync
    request resolved to.

    ON CONFLICT (idempotency_key) DO UPDATE ... RETURNING id: enqueueing
    the same logical job twice (e.g. a retried "Sync Inbox" click, or the
    same provider message id arriving twice) resolves to the existing row,
    not a duplicate insert - the "do update set idempotency_key =
    excluded.idempotency_key" is a no-op write (re-sets the column to its
    own value) used only so RETURNING always yields a row, including on
    conflict; it never touches status/attempt_count/any other column of
    an existing job."""
    result = conn.execute(
        text(
            """
            insert into worker_jobs
                (job_type, aggregate_type, aggregate_id, payload, idempotency_key, actor)
            values
                (:job_type, :aggregate_type, :aggregate_id, cast(:payload as jsonb), :idempotency_key, :actor)
            on conflict (idempotency_key) do update set idempotency_key = excluded.idempotency_key
            returning id
            """
        ),
        {
            "job_type": job_type,
            "aggregate_type": aggregate_type,
            "aggregate_id": str(aggregate_id),
            "payload": json.dumps(payload, default=str),
            "idempotency_key": idempotency_key,
            "actor": actor,
        },
    )
    return int(result.scalar_one())


def claim_next_job(conn: Connection, *, max_attempts: int | None = None) -> dict[str, Any] | None:
    """Atomically claim the oldest pending, due job, using FOR UPDATE SKIP
    LOCKED so two concurrent workers never claim the same row. Returns
    the claimed row (now 'processing') or None if nothing is claimable
    right now. Commits 'processing' immediately (caller wraps in a
    short-lived transaction) so a crash after claiming leaves the row
    visibly stuck rather than silently re-claimable mid-flight - until
    something recovers it - see reclaim_stuck_processing below.

    The attempt is counted here, in the same statement that claims the
    row: attempt_count is the number of attempts STARTED, and the
    returned row carries the incremented value. A worker killed mid-job
    therefore still consumes an attempt (TMS-WORKER-FIX-01). With
    max_attempts, a row that has already used every attempt is never
    claimed - fail_exhausted_pending moves it to 'failed' instead.

    The returned claimed_at and attempt_count together are this claim's
    token: mark_completed / mark_retry / mark_failed only apply while the
    row still carries both, so a worker whose claim was reclaimed or
    retried in the meantime cannot overwrite the newer claim's result.
    Every new claim of a row sets a fresh claimed_at (a later
    transaction's now()) and increments attempt_count."""
    row = conn.execute(
        text(
            """
            update worker_jobs
            set status = 'processing', claimed_at = now(), attempt_count = attempt_count + 1
            where id = (
                select id
                from worker_jobs
                where status = 'pending' and available_at <= now()
                  and (cast(:max_attempts as integer) is null or attempt_count < :max_attempts)
                order by id
                for update skip locked
                limit 1
            )
            returning id, job_type, aggregate_type, aggregate_id, payload, attempt_count, actor, claimed_at
            """
        ),
        {"max_attempts": max_attempts},
    ).mappings().first()
    return dict(row) if row is not None else None


INTERRUPTED_ERROR = "Interrupted before a result was recorded (worker stopped or killed)."
INTERRUPTED_AT_LIMIT_ERROR = "Interrupted before a result was recorded; attempt limit reached."
EXHAUSTED_PENDING_ERROR = "Attempt limit reached before another attempt could start."


def reclaim_stuck_processing(
    conn: Connection, *, older_than: timedelta, max_attempts: int | None = None
) -> list[dict[str, Any]]:
    """Recover jobs stuck in 'processing' because the worker that claimed
    them crashed or was killed before recording a result. Returns one
    {id, job_type, status} per recovered row; status is its new state.

    With max_attempts, a stuck row whose claim already used the last
    allowed attempt moves to the terminal 'failed' state (kept for
    operator recovery via retry_job) instead of going back to 'pending';
    every other stuck row returns to 'pending'. Clearing claimed_at
    voids the stuck claim's token, so its worker - if it is in fact
    still running - can no longer record a result.

    Uses claimed_at, not created_at: a row can sit 'pending' for a long
    time across earlier retries before this particular claim happens, so
    created_at is already stale by the time this claim needs bounding -
    using it would reclaim a row that was claimed a second ago just
    because it was originally created hours ago."""
    # Timezone-aware: a naive UTC value would be read in the session's
    # TimeZone, so outside UTC every in-flight row looked stale.
    cutoff = datetime.now(timezone.utc) - older_than
    rows = conn.execute(
        text(
            """
            update worker_jobs
            set status = case when cast(:max_attempts as integer) is not null and attempt_count >= :max_attempts
                              then 'failed' else 'pending' end,
                last_error = case when cast(:max_attempts as integer) is not null and attempt_count >= :max_attempts
                                  then :at_limit else :interrupted end,
                claimed_at = null
            where status = 'processing' and claimed_at < :cutoff
            returning id, job_type, status
            """
        ),
        {
            "cutoff": cutoff,
            "max_attempts": max_attempts,
            "at_limit": INTERRUPTED_AT_LIMIT_ERROR,
            "interrupted": INTERRUPTED_ERROR,
        },
    ).mappings().all()
    return [dict(r) for r in rows]


def fail_exhausted_pending(conn: Connection, *, max_attempts: int) -> list[dict[str, Any]]:
    """Move 'pending' rows that have already used max_attempts to 'failed'
    (claim_next_job never starts them), so they show up as terminal
    failures for an operator instead of waiting unseen. Returns one
    {id, job_type, status} per row moved."""
    rows = conn.execute(
        text(
            """
            update worker_jobs
            set status = 'failed', claimed_at = null, last_error = :error
            where status = 'pending' and attempt_count >= :max_attempts
            returning id, job_type, status
            """
        ),
        {"max_attempts": max_attempts, "error": EXHAUSTED_PENDING_ERROR},
    ).mappings().all()
    return [dict(r) for r in rows]


_CLAIM_FENCE = "id = :id and status = 'processing' and claimed_at = :claimed_at and attempt_count = :attempt_count"


def _fenced(job_id: int, claimed_at: datetime, attempt_count: int) -> dict[str, Any]:
    return {"id": job_id, "claimed_at": claimed_at, "attempt_count": attempt_count}


def mark_completed(conn: Connection, job_id: int, *, claimed_at: datetime, attempt_count: int) -> bool:
    """Record success for the claim identified by (claimed_at,
    attempt_count), as returned by claim_next_job. Returns False - and
    changes nothing - if that claim no longer owns the row (reclaimed,
    retried, or already resolved)."""
    result = conn.execute(
        text(
            f"""
            update worker_jobs
            set status = 'completed', completed_at = now(), claimed_at = null, last_error = null
            where {_CLAIM_FENCE}
            """
        ),
        _fenced(job_id, claimed_at, attempt_count),
    )
    return (result.rowcount or 0) == 1


def mark_retry(
    conn: Connection, job_id: int, *, claimed_at: datetime, attempt_count: int, error: str, delay: timedelta
) -> bool:
    """Push the job back to 'pending' with a future available_at - the next
    claim (by this worker or another) picks it up once the delay elapses.
    attempt_count is not changed here: claim_next_job already counted this
    attempt. Fenced like mark_completed. Error text passed through
    utils.error_sanitizer by the worker processor before it reaches this
    function - this module does not sanitize, it just persists."""
    params = _fenced(job_id, claimed_at, attempt_count)
    params.update(delay_seconds=delay.total_seconds(), error=error)
    result = conn.execute(
        text(
            f"""
            update worker_jobs
            set status = 'pending',
                available_at = now() + make_interval(secs => :delay_seconds),
                claimed_at = null,
                last_error = :error
            where {_CLAIM_FENCE}
            """
        ),
        params,
    )
    return (result.rowcount or 0) == 1


def mark_failed(conn: Connection, job_id: int, *, claimed_at: datetime, attempt_count: int, error: str) -> bool:
    """Terminal state - attempt_count reached the processor's configured
    max (or the job can never succeed). attempt_count is not changed here:
    claim_next_job already counted this attempt. Fenced like
    mark_completed. Requires an operator to look at last_error and decide
    (requeue via retry_job below, or leave it) - the processor never
    retries a 'failed' row on its own."""
    params = _fenced(job_id, claimed_at, attempt_count)
    params["error"] = error
    result = conn.execute(
        text(
            f"""
            update worker_jobs
            set status = 'failed', claimed_at = null, last_error = :error
            where {_CLAIM_FENCE}
            """
        ),
        params,
    )
    return (result.rowcount or 0) == 1


# ---------------------------------------------------------------------------
# Operator recovery tooling - see scripts/process_worker_jobs.py for the CLI
# surface. Every function here takes only an integer id/status/limit, never
# free text that could shape a query - no injection surface from CLI args.
# ---------------------------------------------------------------------------

_JOB_COLUMNS = (
    "id, job_type, aggregate_type, aggregate_id, status, attempt_count, "
    "available_at, created_at, claimed_at, completed_at, last_error, actor"
)


def list_by_status(conn: Connection, status: str, *, limit: int = 50) -> list[dict[str, Any]]:
    """List jobs in `status`, most recent first. Deliberately excludes
    `payload` - list output is for a quick operator scan, not for reading
    message content; use get_job for that."""
    rows = conn.execute(
        text(f"select {_JOB_COLUMNS} from worker_jobs where status = :status order by id desc limit :limit"),
        {"status": status, "limit": limit},
    ).mappings().all()
    return [dict(r) for r in rows]


def get_job(conn: Connection, job_id: int) -> dict[str, Any] | None:
    """Full row, including payload - for inspecting one specific job by
    id, not for bulk listing (see list_by_status)."""
    row = conn.execute(
        text(f"select {_JOB_COLUMNS}, payload from worker_jobs where id = :id"), {"id": job_id}
    ).mappings().first()
    return dict(row) if row else None


OPERATOR_RETRY_NOTE = "Requeued by operator ({mode}); previous error: "


def _retry_sql(where: str, reset_attempts: bool) -> str:
    # last_error keeps the previous error behind an audit note, so the
    # requeue is visible on the row itself.
    mode = "attempts reset" if reset_attempts else "attempts kept"
    attempts = ", attempt_count = 0" if reset_attempts else ""
    note = OPERATOR_RETRY_NOTE.format(mode=mode).replace("'", "''")
    return (
        f"update worker_jobs set status = 'pending', available_at = now(), claimed_at = null{attempts}, "
        f"last_error = '{note}' || coalesce(last_error, '(none)') where {where}"
    )


def retry_job(
    conn: Connection, job_id: int, *, reset_attempts: bool = False, max_attempts: int | None = None
) -> bool:
    """Manually requeue one 'failed' job - an explicit operator action,
    never automatic. Only rows currently 'failed' are eligible (a
    'pending'/'processing' row doesn't need this - it's already going to
    be picked up or is mid-flight). Preserves the row's identity (same id,
    same idempotency_key - never inserts a new row) and, by default,
    its attempt_count (attempt history) - pass reset_attempts=True to also
    zero it. With max_attempts, a row that has already used every attempt
    is only requeued with reset_attempts=True: otherwise it could never
    start again. The previous last_error is kept behind an audit note.
    Returns False if no eligible row with this id existed (no-op, not an
    error - lets the CLI report "nothing to do")."""
    where = "id = :id and status = 'failed'"
    if max_attempts is not None and not reset_attempts:
        where += " and attempt_count < :max_attempts"
    result = conn.execute(text(_retry_sql(where, reset_attempts)), {"id": job_id, "max_attempts": max_attempts})
    return (result.rowcount or 0) > 0


def count_by_status(conn: Connection) -> dict[str, int]:
    """Aggregate queue depth per status - for a minimal operator/health
    view (Phase 7 STEP 5), not a monitoring platform. Statuses with zero
    rows are simply absent from the returned dict rather than present
    with a 0 - callers that want every known status represented should
    default-fill (see application/jobs/queries.py::get_worker_runtime_status)."""
    rows = conn.execute(text("select status, count(*) as n from worker_jobs group by status")).mappings().all()
    return {row["status"]: int(row["n"]) for row in rows}


def retry_all_failed(conn: Connection, *, reset_attempts: bool = False, max_attempts: int | None = None) -> int:
    """Bulk version of retry_job - requeues every eligible 'failed' row
    (same max_attempts rule). Returns the number of rows requeued."""
    where = "status = 'failed'"
    if max_attempts is not None and not reset_attempts:
        where += " and attempt_count < :max_attempts"
    result = conn.execute(text(_retry_sql(where, reset_attempts)), {"max_attempts": max_attempts})
    return result.rowcount or 0


def has_active_job(conn: Connection, job_type: str) -> bool:
    """True if a job of this type is currently 'pending' or 'processing'
    (not yet terminal). The scheduled inbox.sync producer
    (application/inbox/commands.py::request_scheduled_inbox_sync) uses this
    to avoid stacking a new sync on top of one still queued or mid-fetch -
    overlap prevention, distinct from the idempotency-key window (which only
    collapses same-bucket re-enqueues, not a slow-processing backlog).
    Read-only: no claim, no mutation."""
    row = conn.execute(
        text(
            "select 1 from worker_jobs "
            "where job_type = :job_type and status in ('pending', 'processing') limit 1"
        ),
        {"job_type": job_type},
    ).first()
    return row is not None


def try_acquire_mailbox_sync_lock(conn: Connection, lock_name: str) -> bool:
    """Acquire a transaction-scoped PostgreSQL advisory lock keyed by
    `lock_name`; return True if acquired, False if another session already
    holds it. Used by application/inbox/commands.py::request_scheduled_inbox_sync
    to serialize concurrent scheduled producers.

    Without it, two producers racing across an interval boundary could each
    pass has_active_job + job_exists_for_idempotency_key (neither's INSERT
    committed yet) and enqueue two different-bucket inbox.sync jobs that are
    both active at once - the one guarantee the per-key unique index cannot
    give, since the two keys differ. pg_try_advisory_xact_lock is
    non-blocking (the losing producer skips rather than waits and holds a
    connection) and auto-releases at transaction end, so it cannot leak the
    lock on a crash or interfere with stale-job reclaim.

    PostgreSQL-only, like claim_next_job's FOR UPDATE SKIP LOCKED; the unit
    tests that exercise the command mock this out."""
    return bool(
        conn.execute(
            text("select pg_try_advisory_xact_lock(hashtext(:lock_name))"),
            {"lock_name": lock_name},
        ).scalar()
    )


def job_exists_for_idempotency_key(conn: Connection, idempotency_key: str) -> bool:
    """True if a worker_jobs row already carries this idempotency_key, in
    ANY status (pending/processing/completed/failed). The scheduled
    inbox.sync producer uses this to report an honest "skipped" when a job
    for the current interval window already exists, instead of routing a
    same-window repeat through enqueue_job - whose ON CONFLICT (idempotency_key)
    DO UPDATE is a deliberate no-op (it re-sets the key to its own value and
    returns the existing row's id without ever reverting a completed/failed
    job to pending), which would otherwise be misreported as a fresh
    "queued" enqueue. Read-only."""
    row = conn.execute(
        text("select 1 from worker_jobs where idempotency_key = :key limit 1"),
        {"key": idempotency_key},
    ).first()
    return row is not None


def get_job_type_health(conn: Connection, job_type: str) -> dict[str, Any]:
    """Sanitized health snapshot for one job_type: per-status backlog, the
    last successful completion and that run's processing duration, and the
    most recent failure's already-sanitized last_error (workers/processor.py
    sanitizes before persisting last_error - this never exposes raw SQL,
    credentials, or message bodies). Read-only."""
    counts = conn.execute(
        text("select status, count(*) as n from worker_jobs where job_type = :job_type group by status"),
        {"job_type": job_type},
    ).mappings().all()
    by_status = {row["status"]: int(row["n"]) for row in counts}

    last_success = conn.execute(
        text(
            "select completed_at, extract(epoch from (completed_at - claimed_at)) as duration_seconds "
            "from worker_jobs where job_type = :job_type and status = 'completed' "
            "order by completed_at desc nulls last limit 1"
        ),
        {"job_type": job_type},
    ).mappings().first()

    last_failure = conn.execute(
        text(
            "select last_error from worker_jobs "
            "where job_type = :job_type and status = 'failed' order by id desc limit 1"
        ),
        {"job_type": job_type},
    ).mappings().first()

    return {
        "job_type": job_type,
        "pending": by_status.get("pending", 0),
        "processing": by_status.get("processing", 0),
        "completed": by_status.get("completed", 0),
        "failed": by_status.get("failed", 0),
        "last_success_at": last_success["completed_at"] if last_success else None,
        "last_duration_seconds": (
            float(last_success["duration_seconds"])
            if last_success and last_success["duration_seconds"] is not None
            else None
        ),
        "last_error": last_failure["last_error"] if last_failure else None,
    }


def observe_inbox_block(conn: Connection, key: str, *, payload: dict | None = None,
                        terminal_error: str | None = None) -> str | None:
    """Record an outage or observe an existing block without restarting attempts."""
    stamp = "jsonb_build_object('last_seen', statement_timestamp())"
    if payload is None:
        return conn.execute(text(f"""
            update worker_jobs set payload = payload || {stamp}
            where idempotency_key = :key and job_type = 'inbox.recover_attachment'
            returning status
        """), {"key": key}).scalar_one_or_none()
    return conn.execute(text(f"""
        insert into worker_jobs (job_type, aggregate_type, aggregate_id, payload,
                                 idempotency_key, actor, status, last_error)
        values ('inbox.recover_attachment', 'blocked_email', :digest,
                cast(:payload as jsonb) || {stamp}, :key, 'system:inbox-worker',
                :status, :error)
        on conflict (idempotency_key) do update set payload = worker_jobs.payload || {stamp}
        returning status
    """), {"key": key, "digest": payload["source"], "payload": json.dumps(payload),
           "status": "failed" if terminal_error else "pending", "error": terminal_error}).scalar_one()
