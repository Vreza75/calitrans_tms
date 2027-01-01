# workers/inbox_handlers.py

from __future__ import annotations

"""Phase 7: Inbox job handlers, registered in workers/processor.py::
JOB_HANDLERS. Kept out of workers/processor.py itself so the generic
processor stays free of email-specific branching (Phase 7 design
principle) - this module is the "future side effect" integration point
processor.py's JOB_HANDLERS docstring describes.

Wraps services.operations_inbox_service's existing, unchanged functions
(sync fetch/dedup logic, the message-processing pipeline) - Phase 7
reuses this codebase's proven parsing/sync/classification pipeline, it
does not rewrite it (see docs/architecture/WORKER_RUNTIME.md and
CLAUDE.md's "do not rewrite proven parsing algorithms" rule).

services.operations_inbox_service::sync_operations_email_engine itself
is UNCHANGED and still called directly by the Streamlit "Sync Email
Engine" button (pages_app/operations_inbox.py) and the admin debug sync
(pages_app/email_imports.py) - this module's handle_inbox_sync no longer
calls it (see below); the two paths are now independent, and neither's
behavior depends on the other.
"""

import hashlib
import json
import os
import re
import time
from typing import Any

from services import inbox_evidence, object_storage

# Recorded as the `actor` on inbox.process_message jobs enqueued by the
# worker itself - Phase 7 STEP 22: background processing is system
# execution of previously-authorized work (request_inbox_sync already
# ran require_permission for the human who triggered the sync this job
# chain descends from), not a fresh user-triggered mutation, so it must
# not be attributed to a hardcoded human role like "dispatcher".
SYSTEM_ACTOR_INBOX_WORKER = "system:inbox-worker"


RECOVERY_TERMINAL = "Inbox evidence unresolved. Verify mailbox identity and storage before manual retry."


def _d1_enabled():
    value = os.environ.get("INBOX_D1_ENABLED", "false").strip().lower()
    if value not in ("true", "false"):
        raise ValueError("INBOX_D1_ENABLED must be true or false.")
    return value == "true"


def _blocked_identity(message, message_id):
    # Never persist headers, credentials or message content in a blocked job.
    source = hashlib.sha256(message_id.encode()).hexdigest()
    metadata = message.get("_imap_identity") or {}
    identity = {}
    for name in ("mailbox", "digest", "validity", "uid"):
        value = metadata.get(name) if isinstance(metadata, dict) else None
        pattern = r"[0-9a-f]{64}" if name in ("mailbox", "digest") else r"[1-9][0-9]{0,9}"
        identity[name] = value if isinstance(value, str) and re.fullmatch(pattern, value) else ""
    key = hashlib.sha256(json.dumps([source, identity], sort_keys=True).encode()).hexdigest()
    return f"inbox.recover_attachment:{key}", {"source": source, "identity": identity}


def _enqueue_message(message, message_id, parts, durable):
    from db_client import transaction
    from repositories.worker_job_repo import enqueue_job

    payload = {
        "message": {k: v for k, v in message.items() if k not in ("attachments", "_imap_identity")},
        "pre_saved_attachments": parts,
    }
    if durable:
        payload["inbox_evidence_count"] = len(parts)
    else:
        payload["legacy_local_sync"] = True
    with transaction() as conn:
        enqueue_job(
            conn=conn, job_type="inbox.process_message", aggregate_type="email_message",
            aggregate_id=message_id, payload=payload,
            idempotency_key=f"inbox.process_message:{message_id}", actor=SYSTEM_ACTOR_INBOX_WORKER,
        )


def handle_attachment_recovery(payload):
    from services import email_client
    from services.operations_inbox_service import _email_sync_unique_message_id

    try:
        if not _d1_enabled():
            return False, RECOVERY_TERMINAL
        message = email_client.recover_inbox_message(payload["identity"])
        message_id = _email_sync_unique_message_id(message)
        if hashlib.sha256(message_id.encode()).hexdigest() != payload["source"] or not message.get("attachments"):
            return False, RECOVERY_TERMINAL
        parts = inbox_evidence.persist(message, message_id)
        _enqueue_message(message, message_id, parts, True)
        return True, ""
    except (email_client.UnverifiedMessage, object_storage.StorageNotConfigured, object_storage.InvalidReference):
        return False, RECOVERY_TERMINAL
    except Exception:
        return False, inbox_evidence.UNAVAILABLE


def _fetch_failure_reason(diagnostics: dict, *, fetched_count: int = 0) -> str:
    """Infrastructure-failure reason for a sync fetch, or "" when the fetch
    itself succeeded. Distinguishes "the inbox.sync job ran" from "a mailbox
    was actually retrieved" (the P2 observability gap): a job that logged
    into ZERO mailboxes must fail (bad credentials / connectivity) rather
    than complete as a healthy empty inbox, so the failure is visible via the
    worker job's status + sanitized last_error instead of a silently
    "completed" sync that fetched nothing.

    - fetched_count > 0 -> messages came back, so a mailbox was unambiguously
      retrieved; success regardless of per-account diagnostic flags.
    - accounts_attempted == 0 with errors -> no mailbox could even be
      attempted (unchanged behavior).
    - accounts_attempted == 0 with no errors -> nothing configured; left a
      no-op success, as before (not this change's concern).
    - accounts_attempted > 0, nothing fetched, and zero successful logins ->
      every attempted mailbox login failed; now a failure (previously
      misreported success).
    - at least one successful login -> success (an empty inbox is healthy)."""
    if fetched_count > 0:
        return ""

    errors = diagnostics.get("errors") or []
    accounts_attempted = int(diagnostics.get("accounts_attempted", 0) or 0)
    successful_logins = sum(
        1 for acct in (diagnostics.get("per_account") or []) if acct.get("login_success")
    )

    if accounts_attempted == 0:
        if errors:
            return (
                "No operations email mailbox could be attempted. "
                "Check email addresses and Yahoo app passwords in secrets."
            )
        return ""

    if successful_logins == 0:
        return (
            "Every attempted mailbox login failed - no mailbox was successfully "
            "retrieved. Check Yahoo app passwords in secrets."
        )

    return ""


def handle_inbox_sync(payload: dict[str, Any]) -> tuple[bool, str]:
    """Handler for job_type='inbox.sync' (application/inbox/commands.py::
    request_inbox_sync).

    STEP 16/17: fetches messages and enqueues one inbox.process_message
    job per new message - it does NOT process messages inline anymore
    (that was this handler's batch-3 behavior, safe to change since
    nothing in production depended on it yet - see docs/architecture/
    WORKER_RUNTIME.md). Delegates to _fetch_and_enqueue_inbox_messages
    below rather than services.operations_inbox_service::
    sync_operations_email_engine, which still does full inline processing
    for the Streamlit button's benefit and is otherwise untouched.

    Returns (success, error) per workers/processor.py's handler contract:
    success=False means fetch or attachment infrastructure failed
    (mailbox unreachable, missing credentials, an uncaught exception) -
    not that some individual messages couldn't be enqueued (counted,
    recorded, fetch continues - see _fetch_and_enqueue_inbox_messages).

    payload may override `limit`/`time_budget_seconds`; defaults match
    sync_operations_email_engine's own interactive defaults (docs/
    OPERATIONS_INBOX_REQUIREMENTS.md's Email Sync Requirements section:
    8-12 messages, 20-30s time budget)."""
    limit = int(payload.get("limit", 12))
    time_budget_seconds = int(payload.get("time_budget_seconds", 25))

    result = _fetch_and_enqueue_inbox_messages(limit=limit, time_budget_seconds=time_budget_seconds)

    error = str(result.get("error") or "")
    return (not error), error


def _fetch_and_enqueue_inbox_messages(*, limit: int = 12, time_budget_seconds: int = 25) -> dict:
    """Fetch-only half of the Phase 7 sync/process split (STEP 16/17).
    Same fetch + dedup logic services.operations_inbox_service::
    sync_operations_email_engine already uses (same functions, called the
    same way, unchanged) - the difference is what happens to each new
    message: enqueue an inbox.process_message job, instead of processing
    it inline.

    Default to the master local path. In D1 mode verify private storage
    before enqueue and retain blocked identities separately for recovery.

    Each message's enqueue is its own short transaction (matches
    repositories/worker_job_repo.py's "conn is short-lived, one per
    logical write" convention) - a time-budget cutoff mid-loop still
    preserves every enqueue already committed, not just the ones from a
    single all-or-nothing batch."""
    from db_client import transaction
    from repositories.worker_job_repo import observe_inbox_block
    from services.operations_inbox_service import (
        _save_operations_email_attachments,
        _email_sync_unique_message_id,
        compute_fetch_time_budget,
        compute_insert_loop_deadline,
        ensure_operations_email_sync_schema,
        load_existing_operations_email_lookup,
        operations_email_already_imported,
        safe_str,
    )

    started = time.perf_counter()
    try:
        time_budget_seconds = max(5, int(time_budget_seconds or 25))
    except Exception:
        time_budget_seconds = 25
    deadline = started + time_budget_seconds

    result: dict[str, Any] = {
        "fetched": 0,
        "inbound_fetched": 0,
        "outbound_fetched": 0,
        "enqueued": 0,
        "skipped": 0,
        "errors": 0,
        "elapsed_seconds": None,
        "stopped_early": False,
        "error": "",
        "error_messages": [],
    }

    try:
        durable = _d1_enabled()
        ensure_operations_email_sync_schema()
        from services import email_client

        elapsed_before_fetch = time.perf_counter() - started
        fetch_time_budget = compute_fetch_time_budget(time_budget_seconds, elapsed_before_fetch)
        messages = (
            email_client.fetch_operations_email_sync(
                limit=int(limit or 12), time_budget_seconds=fetch_time_budget,
                **({"capture_identity": True} if durable else {}),
            )
            or []
        )
        diagnostics = email_client.get_last_operations_email_sync_diagnostics()
        result["diagnostics"] = diagnostics
        result["successful_logins"] = sum(
            1 for acct in (diagnostics.get("per_account") or []) if acct.get("login_success")
        )
        result["error"] = _fetch_failure_reason(diagnostics, fetched_count=len(messages))
        result["fetched"] = len(messages)
        result["inbound_fetched"] = sum(
            1 for item in messages if safe_str(item.get("direction")).lower() != "outbound"
        )
        result["outbound_fetched"] = sum(
            1 for item in messages if safe_str(item.get("direction")).lower() == "outbound"
        )

        lookup_limit = max(1000, min(3000, int(limit or 12) * 40))
        existing_lookup = load_existing_operations_email_lookup(limit=lookup_limit)
        enqueue_deadline = compute_insert_loop_deadline(deadline, time.perf_counter())

        for message in messages:
            subject = safe_str(message.get("subject")) or "(no subject)"
            sender = safe_str(message.get("from")) or safe_str(message.get("sender")) or "(unknown sender)"
            received_at = safe_str(message.get("received_at")) or None
            message_id = _email_sync_unique_message_id(message)

            if time.perf_counter() >= enqueue_deadline:
                result["stopped_early"] = True
                result["error_messages"].append(
                    "Email fetch-and-enqueue stopped after reaching the time budget."
                )
                break

            if operations_email_already_imported(
                message_id, subject=subject, sender=sender, received_at=received_at, lookup=existing_lookup
            ):
                result["skipped"] += 1
                continue

            if durable and message.get("attachments"):
                key, blocked = _blocked_identity(message, message_id)
                try:
                    with transaction() as conn:
                        status = observe_inbox_block(conn, key)
                except Exception:
                    result["error"] = "Inbox recovery check failed. Reconcile mailbox immediately."
                    return result
                if status:
                    result["skipped"] += 1
                    if status != "completed":
                        result["error"] = "Inbox evidence blocked. Inspect inbox.recover_attachment jobs."
                    continue

            if durable:
                try:
                    parts = inbox_evidence.persist(message, message_id)
                except Exception as exc:
                    result["errors"] += 1
                    identity = blocked["identity"]
                    if not email_client.valid_imap_identity(identity):
                        failure = "unverified_identity"
                    elif isinstance(exc, (object_storage.StorageNotConfigured, object_storage.InvalidReference)):
                        failure = "configuration"
                    else:
                        failure = "storage_unavailable"
                    blocked["failure"] = failure
                    terminal = None if failure == "storage_unavailable" else RECOVERY_TERMINAL
                    try:
                        with transaction() as conn:
                            observe_inbox_block(conn, key, payload=blocked, terminal_error=terminal)
                    except Exception:
                        result["error"] = "Inbox recovery record failed. Reconcile mailbox immediately."
                        return result
                    result["error"] = "Inbox evidence unavailable. Inspect inbox.recover_attachment jobs."
                    result["error_messages"].append(result["error"])
                    continue
            else:
                try:
                    parts = _save_operations_email_attachments(message, message_id)
                except Exception:
                    parts = []
                    result["error_messages"].append("Local attachment save failed.")

            try:
                _enqueue_message(message, message_id, parts, durable)
                result["enqueued"] += 1
                existing_lookup.setdefault("by_message_id", {})[message_id.lower()] = {
                    "source_message_id": message_id
                }
            except Exception:
                result["errors"] += 1
                result["error_messages"].append("Message enqueue failed.")
                if durable:
                    result["error"] = "Message enqueue failed. Reconcile mailbox immediately."

    except Exception as exc:
        result["error"] = str(exc)

    result["elapsed_seconds"] = round(time.perf_counter() - started, 2)
    return result


def handle_inbox_process_message(payload: dict[str, Any]) -> tuple[bool, str]:
    """Handler for job_type='inbox.process_message', enqueued by
    _fetch_and_enqueue_inbox_messages above (via handle_inbox_sync).

    Verify and parse the complete manifest before the existing insertion
    pipeline. Old jobs retain the historical local metadata format.

    After a successful insert, reconciles the touched conversation's
    status (services.operations_inbox_service::sync_conversation_status)
    - sync_operations_email_engine does the same thing, batched once
    across all touched conversations at the end of a whole sync run; here
    it happens once per processed message instead, since jobs process
    independently and a whole-sync-run boundary no longer exists in the
    async model. Best-effort, matching sync_operations_email_engine's own
    swallowed-failure behavior for this step (a reconciliation failure
    must not fail the whole job - the message itself was already
    successfully inserted).

    No try/except around the insert itself: _prepare_operations_email_
    record (called inside) already catches every parse/attachment/
    classification/triage failure internally and returns
    processing_errors instead of raising - proven by tests/
    test_operations_email_insert_resilience.py. Only the persist step's
    DB insert can still raise, and that IS a genuine infrastructure
    failure, correctly left to propagate to workers/processor.py's
    generic exception handling (retry, then terminal-fail) rather than
    caught and misreported as success here."""
    from services.operations_inbox_service import (
        _email_sync_unique_message_id, _insert_operations_email_message, sync_conversation_status,
    )

    message = payload.get("message") or {}
    pre_saved_attachments = payload.get("pre_saved_attachments", [])
    if "inbox_evidence_count" in payload:
        try:
            pre_saved_attachments = inbox_evidence.restore(
                pre_saved_attachments, _email_sync_unique_message_id(message), payload["inbox_evidence_count"]
            )
        except Exception:
            return False, inbox_evidence.UNAVAILABLE
    elif payload.get("legacy_local_sync") is True:
        # Preserve master processing of local metadata even on an ephemeral host.
        if any("inbox_evidence_version" in item or str(item.get("file_path")).startswith(inbox_evidence.PREFIX)
               for item in pre_saved_attachments):
            return False, inbox_evidence.UNAVAILABLE
    elif pre_saved_attachments:
        # Pre-upgrade jobs can still use their original files on the owning
        # host. Never acknowledge a missing attachment or downgrade a D1 job.
        from services.operations_attachment_core import read_attachment_bytes

        for item in pre_saved_attachments:
            path = str(item.get("file_path") or "")
            if not path or path.startswith(inbox_evidence.PREFIX) or "inbox_evidence_version" in item:
                return False, inbox_evidence.UNAVAILABLE
            try:
                if not read_attachment_bytes(path, item.get("content_sha256") or ""):
                    return False, inbox_evidence.UNAVAILABLE
            except (OSError, object_storage.StorageError):
                return False, inbox_evidence.UNAVAILABLE

    inserted = _insert_operations_email_message(message, pre_saved_attachments=pre_saved_attachments)

    conversation_key = inserted.get("conversation_key")
    if conversation_key:
        try:
            sync_conversation_status(conversation_key)
        except Exception:
            pass

    return True, ""
