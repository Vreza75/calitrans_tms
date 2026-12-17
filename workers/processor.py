# workers/processor.py

from __future__ import annotations

"""Phase 7: durable worker job processor. Framework-neutral - no
Streamlit import - runnable from scripts/process_worker_jobs.py, a
future dedicated worker process, or a scheduled job. Not embedded in
Streamlit rendering.

Lifecycle per job (see repositories/worker_job_repo.py's module
docstring for why claim and result are two separate short transactions):

    claim (short transaction, commits immediately)
        -> perform the job's actual work (no open transaction during this -
           email retrieval, PDF parsing, AI calls, network requests)
    result (short transaction: worker_jobs status, and - once a handler
            needs it - any accompanying domain-state projection, same
            _PROJECTORS pattern as services/outbox_processor.py; no
            handler needs one yet, so none exists here)

A crash between claim-commit and result-commit leaves the job
'processing' - repositories.worker_job_repo.reclaim_stuck_processing
recovers those automatically at the start of every process_pending() run
(see RECLAIM_STALE_AFTER below), not only via an operator's explicit
call.

Handler contract - IMPORTANT (Phase 7 design principle: distinguish
processing failure from review outcome): a handler returns
(success, error) where `success=False` means the job's own code failed
to execute (infrastructure/program error - network unreachable, parser
raised, missing config) and should retry/eventually terminal-fail.
Business ambiguity a handler successfully processes (e.g. "this email
was fetched, parsed, and classified, but the booking number is
ambiguous") is NOT a handler failure - the handler returns
success=True and encodes that ambiguity in whatever domain state it
writes (e.g. a work item's review_status = 'Needs Review'), the same
way services.operations_inbox_service already distinguishes "processed
successfully, flagged for human review" from an actual exception today.
workers/inbox_handlers.py::handle_inbox_sync follows this contract
already; a future inbox.process_message handler must too - not report
success=False for a parse it completed but couldn't fully resolve - see
docs/architecture/WORKER_RUNTIME.md.

Delivery guarantee, same as services/outbox_processor.py: **at-least-
once**, not exactly-once. If a worker crashes after a handler's work
genuinely completed but before mark_completed() commits, the job is
later reclaimed as stale and reprocessed - handlers must be safe to run
more than once for the same logical job (idempotent effects), the same
requirement Phase 6B's document finalize met by checking "does the
final file already exist" before acting.

Attempt limit and time limit (TMS-WORKER-FIX-01): claim_next_job counts
the attempt as it claims, so a job that hangs or kills its worker still
uses up an attempt; reclaim moves a stuck job that has used its last
attempt to 'failed' instead of back to 'pending'. Each handler runs in
its own child process with a wall-clock limit (job_timeout_seconds); on
timeout the whole child process group is killed, so the handler cannot
commit anything afterwards (an uncommitted transaction dies with its
connection), and the job is recorded as a retry or failure like any
other handler failure. Logs carry job id, type, attempt, outcome and
duration only - never payload or error text, which may hold customer
content.
"""

import json
import logging
import math
import multiprocessing
import os
import signal
import time
from datetime import timedelta
from typing import Any, Callable

import db_client
from db_client import transaction
from repositories import worker_job_repo
from utils.error_sanitizer import sanitize_exception_message, sanitize_message
from workers.inbox_handlers import handle_inbox_process_message, handle_inbox_sync

logger = logging.getLogger("workers.processor")

# Bounded retry: a job that has started MAX_ATTEMPTS attempts without
# succeeding moves to the terminal 'failed' state instead of retrying
# forever - an operator must look at it (see repositories.worker_job_repo.
# mark_failed's docstring). attempt_count counts attempts started
# (claim_next_job increments it), so hung/killed attempts count too.
MAX_ATTEMPTS = 5
_BASE_BACKOFF_SECONDS = 30
_MAX_BACKOFF_SECONDS = 3600

# Crash-window A (worker claims a job, commits 'processing', then dies
# before recording a result): process_pending reclaims any job that has
# sat 'processing' longer than this on every run. Must stay longer than
# any job's time limit (enforced in job_timeout_seconds below), so a job
# still running inside its limit is never reclaimed under it.
RECLAIM_STALE_AFTER = timedelta(minutes=15)

# Wall-clock limit per job, overridable by WORKER_JOB_TIMEOUT_SECONDS or
# scripts/process_worker_jobs.py --job-timeout-seconds.
DEFAULT_JOB_TIMEOUT_SECONDS = 120
_TIMEOUT_ENV = "WORKER_JOB_TIMEOUT_SECONDS"
_KILL_GRACE_SECONDS = 5

# job_type -> handler(payload) -> (success, error). error is "" on
# success, never None, so callers can always str() it safely. Registering
# a new job_type here is the whole integration point for a future job
# type. A claimed job with no registered handler fails cleanly - see
# process_one below - rather than sitting unprocessed with no operator
# visibility. Handlers must be module-level functions (picklable) and
# safe to run more than once (at-least-once delivery, see above).
JOB_HANDLERS: dict[str, Callable[[dict[str, Any]], tuple[bool, str]]] = {
    "inbox.sync": handle_inbox_sync,
    "inbox.process_message": handle_inbox_process_message,
}


def job_timeout_seconds(override: float | None = None) -> float:
    """The per-job wall-clock limit: override, else WORKER_JOB_TIMEOUT_SECONDS,
    else DEFAULT_JOB_TIMEOUT_SECONDS. Must be positive and shorter than
    RECLAIM_STALE_AFTER (a longer limit would let reclaim hand a still-
    running job to a second worker)."""
    raw = override if override is not None else os.environ.get(_TIMEOUT_ENV) or DEFAULT_JOB_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{_TIMEOUT_ENV} must be a number of seconds.") from None
    limit = RECLAIM_STALE_AFTER.total_seconds()
    if not 0 < value < limit:
        raise ValueError(f"Job timeout must be greater than 0 and less than {int(limit)} seconds.")
    return value


def _backoff_for(failed_attempts: int) -> timedelta:
    """Exponential backoff, capped - not a full scheduler, just enough to
    avoid hammering a failing dependency (30s, 60s, 120s, 240s, ...
    capped at 1 hour). Same formula as services/outbox_processor.py,
    keyed by failed attempts before this one (so the first retry still
    waits 30s now that attempt_count is counted at claim)."""
    seconds = min(_BASE_BACKOFF_SECONDS * (2**failed_attempts), _MAX_BACKOFF_SECONDS)
    return timedelta(seconds=seconds)


def _parse_payload(raw: Any) -> dict[str, Any]:
    return raw if isinstance(raw, dict) else json.loads(raw)


def _mp_context():
    """fork where the platform has it (Linux runners: no re-import cost),
    spawn elsewhere (Windows development)."""
    methods = multiprocessing.get_all_start_methods()
    return multiprocessing.get_context("fork" if "fork" in methods else "spawn")


def _child_main(handler, payload, result_conn, timeout_seconds: float) -> None:
    # Own process group, so a timeout kill also reaches anything the
    # handler started (e.g. an OCR subprocess).
    if hasattr(os, "setpgid"):
        try:
            os.setpgid(0, 0)
        except OSError:
            pass
    # Backstop for when the parent worker itself is killed mid-job and can
    # no longer enforce the limit: SIGALRM's default action ends this
    # process shortly after its limit even with nobody watching.
    if hasattr(signal, "alarm"):
        signal.alarm(math.ceil(timeout_seconds) + _KILL_GRACE_SECONDS)
    try:
        try:
            success, error = handler(payload)
            result = (bool(success), str(error or ""))
        except BaseException as exc:  # noqa: BLE001 - report every handler failure to the parent
            result = (False, sanitize_exception_message(exc))
        result_conn.send(result)
    finally:
        result_conn.close()
        db_client.dispose_engine_pools()


def _kill(process) -> None:
    if not process.is_alive():
        process.join(_KILL_GRACE_SECONDS)
        return
    killed = False
    if hasattr(os, "killpg"):
        try:
            os.killpg(process.pid, signal.SIGKILL)
            killed = True
        except (ProcessLookupError, PermissionError):
            pass  # child had not created its own group yet
    if not killed:
        process.kill()
    process.join(_KILL_GRACE_SECONDS)


def _run_handler(handler, payload: dict[str, Any], timeout_seconds: float) -> tuple[bool, str, bool]:
    """Run one handler in a child process. Returns (success, error,
    timed_out). On timeout the child's process group is killed before
    this returns, so the handler can make no further changes."""
    # The child must not inherit this process's pooled connection sockets.
    db_client.dispose_engine_pools()
    ctx = _mp_context()
    receiver, sender = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_child_main, args=(handler, payload, sender, timeout_seconds), daemon=True)
    process.start()
    sender.close()
    try:
        if not receiver.poll(timeout_seconds):
            _kill(process)
            return False, f"Job exceeded its {timeout_seconds:g}s time limit and was stopped.", True
        try:
            success, error = receiver.recv()
        except EOFError:
            success, error = False, "Job process exited without reporting a result."
        _kill(process)
        return success, error, False
    finally:
        receiver.close()


def process_one(*, timeout_seconds: float | None = None) -> dict[str, Any] | None:
    """Claim and process exactly one pending, due worker job. Returns a
    small result dict for logging/observability, or None if nothing was
    claimable right now (an empty queue is not an error)."""
    timeout = job_timeout_seconds(timeout_seconds)
    with transaction() as conn:
        job = worker_job_repo.claim_next_job(conn)
    if job is None:
        return None

    job_id, job_type, attempt = job["id"], job["job_type"], job["attempt_count"]
    started = time.monotonic()
    logger.info("job start id=%s type=%s attempt=%s/%s", job_id, job_type, attempt, MAX_ATTEMPTS)

    handler = JOB_HANDLERS.get(job_type)
    timed_out = False
    if handler is None:
        error = f"No handler registered for job_type={job_type!r}."
        with transaction() as conn:
            worker_job_repo.mark_failed(conn, job_id, error=error)
        outcome = "failed"
    else:
        try:
            payload = _parse_payload(job["payload"])
            success, error, timed_out = _run_handler(handler, payload, timeout)
            # Sanitized here too, not just on the exception path: a
            # handler's own returned failure string never passes through
            # sanitize_exception_message - every write to worker_jobs.
            # last_error goes through this one choke point.
            error = sanitize_message(error) if error else error
        except Exception as exc:  # noqa: BLE001 - one job must not crash the whole processor loop
            success, error = False, sanitize_exception_message(exc)

        with transaction() as conn:
            if success:
                worker_job_repo.mark_completed(conn, job_id)
                outcome = "completed"
            elif attempt >= MAX_ATTEMPTS:
                worker_job_repo.mark_failed(conn, job_id, error=error)
                outcome = "failed"
            else:
                worker_job_repo.mark_retry(conn, job_id, error=error, delay=_backoff_for(attempt - 1))
                outcome = "retrying"

    logger.info(
        "job end id=%s type=%s attempt=%s/%s outcome=%s timed_out=%s duration_ms=%d",
        job_id, job_type, attempt, MAX_ATTEMPTS, outcome, "yes" if timed_out else "no",
        (time.monotonic() - started) * 1000,
    )
    return {"id": job_id, "job_type": job_type, "outcome": outcome, "error": error, "timed_out": timed_out}


def process_pending(
    *,
    max_jobs: int = 50,
    timeout_seconds: float | None = None,
    max_runtime_seconds: float | None = None,
) -> list[dict[str, Any]]:
    """Process up to max_jobs pending jobs, stopping early once nothing is
    claimable or, when max_runtime_seconds is set, once that much time has
    passed (no new job is claimed after it; the job in progress still has
    its own time limit). No daemon, no scheduler loop - scripts/
    process_worker_jobs.py calls this once per invocation.

    Reclaims stale 'processing' jobs (see RECLAIM_STALE_AFTER) before
    claiming anything new, failing those that already used their last
    attempt - crash-window A's fix."""
    timeout = job_timeout_seconds(timeout_seconds)
    with transaction() as conn:
        recovered = worker_job_repo.reclaim_stuck_processing(
            conn, older_than=RECLAIM_STALE_AFTER, max_attempts=MAX_ATTEMPTS
        )
    if recovered:
        logger.info("recovered %s interrupted job(s)", recovered)

    started = time.monotonic()
    results = []
    for _ in range(max_jobs):
        if max_runtime_seconds is not None and time.monotonic() - started >= max_runtime_seconds:
            logger.info("run time budget of %gs reached; leaving remaining jobs for the next run", max_runtime_seconds)
            break
        result = process_one(timeout_seconds=timeout)
        if result is None:
            break
        results.append(result)
    return results
