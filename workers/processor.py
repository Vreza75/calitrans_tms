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
its own process group with a wall-clock limit (job_timeout_seconds). A
supervisor process leads the group and kills all of it when the handler
exits, the limit passes or the worker disappears; the worker also kills
the group after every job. So the handler cannot commit anything after
its limit (an uncommitted transaction dies with its connection) and no
descendant outlives the job. Results are fenced by the claim's token
(see worker_job_repo.claim_next_job): a worker whose claim was reclaimed
meanwhile records nothing ('superseded'). Logs carry job id, type, attempt, outcome and
duration only - never payload or error text, which may hold customer
content.
"""

import json
import logging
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
from workers.inbox_handlers import (
    RECOVERY_TERMINAL, handle_attachment_recovery, handle_inbox_process_message, handle_inbox_sync,
)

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
    "inbox.recover_attachment": handle_attachment_recovery,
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


_PROCESS_GROUPS = hasattr(os, "fork") and hasattr(os, "killpg") and hasattr(os, "setpgid")


def _mp_context():
    """fork where the platform has it (Linux runners: no re-import cost),
    spawn elsewhere (Windows development)."""
    methods = multiprocessing.get_all_start_methods()
    return multiprocessing.get_context("fork" if "fork" in methods else "spawn")


def _handler_main(handler, payload, result_conn) -> None:
    """Run the handler and send (success, error) to the worker."""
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


def _supervisor_main(handler, payload, result_conn, liveness_reader, liveness_writer, timeout_seconds: float) -> None:
    """Leader of the job's process group (POSIX). Forks the handler into
    the group, then waits until the handler exits, the limit (plus grace)
    passes, or the worker disappears (its end of the liveness pipe
    closes) - and in every case kills the whole group, itself included.
    Runs no handler code, so nothing the handler does can keep it from
    cleaning up, and descendants never outlive the job."""
    liveness_writer.close()  # only the worker holds the write end
    try:
        os.setpgid(0, 0)
    except OSError:
        pass  # the worker already placed us in our own group
    deadline = time.monotonic() + timeout_seconds + _KILL_GRACE_SECONDS
    try:
        handler_pid = os.fork()
        if handler_pid == 0:
            try:
                liveness_reader.close()
                _handler_main(handler, payload, result_conn)
            finally:
                os._exit(0)
        result_conn.close()
        while True:
            if os.waitpid(handler_pid, os.WNOHANG)[0]:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0 or liveness_reader.poll(min(remaining, 0.1)):
                break
    finally:
        if os.getpgid(0) == os.getpid():
            os.killpg(0, signal.SIGKILL)  # the job's own group: handler, descendants, this process
        else:  # never signal a group we do not lead (it would include the worker)
            try:
                os.kill(handler_pid, signal.SIGKILL)
            except (NameError, ProcessLookupError):
                pass
            os._exit(1)


def _stop(process) -> None:
    """Kill the job's whole process group (or just the process without
    groups) and reap it. The group is killed before the leader is
    reaped, so its id cannot have been reused, and whether or not the
    leader has already exited."""
    if _PROCESS_GROUPS:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # group already gone
    process.join(_KILL_GRACE_SECONDS)
    if process.is_alive():
        process.kill()
        process.join(_KILL_GRACE_SECONDS)


def _run_handler(handler, payload: dict[str, Any], timeout_seconds: float) -> tuple[bool, str, bool]:
    """Run one handler in its own process group. Returns (success, error,
    timed_out). Before this returns - after success, failure or timeout -
    every process of the job has been killed, so the handler can make no
    further changes; an uncommitted transaction dies with its
    connection."""
    # The job processes must not inherit this process's pooled sockets.
    db_client.dispose_engine_pools()
    ctx = _mp_context()
    receiver, sender = ctx.Pipe(duplex=False)
    supervised = _PROCESS_GROUPS and ctx.get_start_method() == "fork"
    if supervised:
        liveness_reader, liveness_writer = ctx.Pipe(duplex=False)
        process = ctx.Process(
            target=_supervisor_main,
            args=(handler, payload, sender, liveness_reader, liveness_writer, timeout_seconds),
            daemon=True,
        )
    else:
        process = ctx.Process(target=_handler_main, args=(handler, payload, sender), daemon=True)
    process.start()
    if supervised:
        # Set the group from this side too, so it exists before any kill below.
        try:
            os.setpgid(process.pid, process.pid)
        except OSError:
            pass  # the supervisor already did (or already exited)
        liveness_reader.close()
    sender.close()
    try:
        if not receiver.poll(timeout_seconds):
            return False, f"Job exceeded its {timeout_seconds:g}s time limit and was stopped.", True
        try:
            success, error = receiver.recv()
        except EOFError:
            success, error = False, "Job process exited without reporting a result."
        return success, error, False
    finally:
        _stop(process)
        receiver.close()
        if supervised:
            liveness_writer.close()


def _outcome(job: dict[str, Any], *, success: bool, error: str) -> str:
    """Record this claim's result; 'superseded' if the claim no longer
    owns the row (reclaimed or retried meanwhile) - nothing is written."""
    claim = {"claimed_at": job["claimed_at"], "attempt_count": job["attempt_count"]}
    with transaction() as conn:
        if success:
            return "completed" if worker_job_repo.mark_completed(conn, job["id"], **claim) else "superseded"
        unresolved = job.get("job_type") == "inbox.recover_attachment" and error == RECOVERY_TERMINAL
        if unresolved or job["attempt_count"] >= MAX_ATTEMPTS:
            return "failed" if worker_job_repo.mark_failed(conn, job["id"], error=error, **claim) else "superseded"
        recorded = worker_job_repo.mark_retry(
            conn, job["id"], error=error, delay=_backoff_for(job["attempt_count"] - 1), **claim
        )
        return "retrying" if recorded else "superseded"


def process_one(*, timeout_seconds: float | None = None) -> dict[str, Any] | None:
    """Claim and process exactly one pending, due worker job. Returns a
    small result dict for logging/observability, or None if nothing was
    claimable right now (an empty queue is not an error)."""
    timeout = job_timeout_seconds(timeout_seconds)
    with transaction() as conn:
        job = worker_job_repo.claim_next_job(conn, max_attempts=MAX_ATTEMPTS)
    if job is None:
        return None

    job_id, job_type, attempt = job["id"], job["job_type"], job["attempt_count"]
    started = time.monotonic()
    logger.info("job start id=%s type=%s attempt=%s/%s", job_id, job_type, attempt, MAX_ATTEMPTS)

    handler = JOB_HANDLERS.get(job_type)
    timed_out = False
    if handler is None:
        error = f"No handler registered for job_type={job_type!r}."
        claim = {"claimed_at": job["claimed_at"], "attempt_count": attempt}
        with transaction() as conn:
            outcome = "failed" if worker_job_repo.mark_failed(conn, job_id, error=error, **claim) else "superseded"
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
        outcome = _outcome(job, success=success, error=error)

    logger.info(
        "job end id=%s type=%s attempt=%s/%s outcome=%s timed_out=%s duration_ms=%d",
        job_id, job_type, attempt, MAX_ATTEMPTS, outcome, "yes" if timed_out else "no",
        (time.monotonic() - started) * 1000,
    )
    return {"id": job_id, "job_type": job_type, "outcome": outcome, "error": error, "timed_out": timed_out}


def _recovery_results(rows: list[dict[str, Any]], error: str) -> list[dict[str, Any]]:
    """Report rows that recovery moved to 'failed' like processed jobs,
    so the CLI's exit status counts them."""
    return [
        {"id": r["id"], "job_type": r["job_type"], "outcome": "failed", "error": error, "timed_out": False}
        for r in rows
        if r["status"] == "failed"
    ]


def recover_jobs(*, older_than: timedelta = RECLAIM_STALE_AFTER) -> list[dict[str, Any]]:
    """Reclaim stale 'processing' jobs (failing those that used their last
    attempt) and fail 'pending' jobs that are already at the attempt
    limit. Returns the jobs this moved to 'failed', in process_one's
    result shape."""
    with transaction() as conn:
        reclaimed = worker_job_repo.reclaim_stuck_processing(conn, older_than=older_than, max_attempts=MAX_ATTEMPTS)
        exhausted = worker_job_repo.fail_exhausted_pending(conn, max_attempts=MAX_ATTEMPTS)
    failed = _recovery_results(reclaimed, worker_job_repo.INTERRUPTED_AT_LIMIT_ERROR)
    failed += _recovery_results(exhausted, worker_job_repo.EXHAUSTED_PENDING_ERROR)
    if reclaimed or exhausted:
        logger.info(
            "recovered %s interrupted job(s); %s moved to failed at the attempt limit", len(reclaimed), len(failed)
        )
    return failed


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

    Runs recover_jobs first (crash-window A's fix); jobs it moves to
    'failed' lead the returned list."""
    timeout = job_timeout_seconds(timeout_seconds)
    results = recover_jobs()

    started = time.monotonic()
    for _ in range(max_jobs):
        if max_runtime_seconds is not None and time.monotonic() - started >= max_runtime_seconds:
            logger.info("run time budget of %gs reached; leaving remaining jobs for the next run", max_runtime_seconds)
            break
        result = process_one(timeout_seconds=timeout)
        if result is None:
            break
        results.append(result)
    return results
