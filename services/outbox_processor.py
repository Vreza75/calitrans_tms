# services/outbox_processor.py

from __future__ import annotations

"""Phase 6: transactional outbox processor. Framework-neutral - no
Streamlit import - runnable from scripts/process_outbox.py, a future
worker, or a scheduled job. Not embedded in Streamlit rendering.

Lifecycle per event (see repositories/outbox_repo.py's module docstring
for why claim and result are two separate short transactions):

    claim (short transaction, commits immediately)
        -> perform external side effect (no open transaction during this)
    result (short transaction: outbox_events status + any accompanying
            audit-row projection, e.g. dispatch_messages.delivery_status)

A crash between claim-commit and result-commit leaves the event
'processing' - repositories.outbox_repo.reclaim_stuck_processing recovers
those automatically at the start of every process_pending() run (see
RECLAIM_STALE_AFTER below), not only via an operator's explicit call.

Delivery guarantee, stated precisely (see docs/architecture/OUTBOX.md's
"Crash windows and delivery guarantees" section for the full analysis):
this processor provides **at-least-once** delivery, not exactly-once.
If a worker crashes after the external call (e.g. Twilio) has already
succeeded but before mark_delivered() commits, the event is later
reclaimed as stale and reprocessed - the handler runs again and a
second message is sent. services/driver_sms_service.py's Twilio
integration has no confirmed provider-side idempotency mechanism in this
codebase (not verified against current Twilio API capabilities in this
pass - a documented future improvement, not assumed here), so this
duplicate-send risk is not eliminated, only minimized: the window
between the handler call returning and mark_delivered() committing is
kept as small as possible (one function call, no other work in between),
and RECLAIM_STALE_AFTER is set well above any realistic single handler
call so a merely-slow (not crashed) worker is never falsely reclaimed.
"""

import json
from datetime import timedelta
from typing import Any, Callable

from db_client import transaction
from repositories import outbox_repo
from utils.error_sanitizer import sanitize_exception_message, sanitize_message

# Bounded retry: after MAX_ATTEMPTS failed deliveries, an event moves to
# the terminal 'failed' state instead of retrying forever - an operator
# must look at it (see repositories.outbox_repo.mark_failed's docstring).
MAX_ATTEMPTS = 5
_BASE_BACKOFF_SECONDS = 30
_MAX_BACKOFF_SECONDS = 3600

# Crash-window A (worker claims an event, commits 'processing', then dies
# before calling the handler): process_pending automatically reclaims any
# event that has sat 'processing' longer than this on every run, so a
# crashed claim self-heals on the next periodic invocation without an
# operator having to remember `--reclaim-stuck-minutes`. Comfortably
# longer than any realistic single handler call (Twilio's own HTTP
# timeout is 15s - see services/driver_sms_service.py) so a merely-slow,
# still-alive worker is never falsely reclaimed and double-processed
# while genuinely still working.
RECLAIM_STALE_AFTER = timedelta(minutes=10)


class SkipEvent(Exception):
    """Raised by a handler to mark its event terminally 'skipped' - the side
    effect was deliberately not performed (e.g. SMS globally disabled), which
    is neither success (nothing was delivered) nor failure (nothing went
    wrong, no retry wanted). process_one catches this before the generic
    exception path and calls outbox_repo.mark_skipped - a terminal state, so
    re-enabling the feature later never re-delivers events created while it
    was off."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _backoff_for(attempt_count: int) -> timedelta:
    """Exponential backoff, capped - not a full scheduler, just enough to
    avoid hammering a provider that's already failing (30s, 60s, 120s,
    240s, ... capped at 1 hour)."""
    seconds = min(_BASE_BACKOFF_SECONDS * (2**attempt_count), _MAX_BACKOFF_SECONDS)
    return timedelta(seconds=seconds)


def _handle_driver_dispatch_sms(payload: dict[str, Any]) -> tuple[bool, str | None, str]:
    """Handler for event_type='driver_dispatch_sms' - the one Phase 6
    event type (application/loads/commands.py::
    mark_load_ready_to_dispatch). Returns (success, provider_message_id,
    error) - error is "" on success, never None, so callers can always
    str() it safely.

    If SMS is globally disabled (SMS_ENABLED false - the default), this raises
    SkipEvent BEFORE importing or calling the Twilio-backed send_sms, so no
    external request is ever made; process_one then marks the event terminally
    'skipped' with no retry."""
    from services.driver_sms_service import sms_enabled

    if not sms_enabled():
        raise SkipEvent("SMS disabled")

    from services.driver_sms_service import send_sms

    sent, sid_or_error = send_sms(payload["to"], payload["message"])
    if sent:
        return True, sid_or_error, ""
    return False, None, str(sid_or_error)


def _handle_document_finalize(payload: dict[str, Any]) -> tuple[bool, str | None, str]:
    """Handler for event_type='document.file.finalize' - Phase 6B
    (application/documents/commands.py::attach_load_document). Atomically
    moves a staged upload to its final storage path - see
    services/document_storage_service.py::finalize for the idempotency/
    checksum-verification details. No "provider_message_id" concept here
    (that's an SMS-specific idea); always returns None for it."""
    from services.document_storage_service import finalize

    success, error = finalize(
        staging_relative_path=payload["staging_path"],
        final_storage_key=payload["final_storage_key"],
        expected_checksum=payload["checksum"],
    )
    return success, None, error


# event_type -> handler(payload) -> (success, provider_message_id, error).
# Registering a new event_type here is the whole integration point for a
# future side effect (email, Motive, webhooks) - see docs/architecture/
# OUTBOX.md's "Future integrations" section for the naming convention
# (e.g. "motive.load.sync") new event types should follow.
_EVENT_HANDLERS: dict[str, Callable[[dict[str, Any]], tuple[bool, str | None, str]]] = {
    "driver_dispatch_sms": _handle_driver_dispatch_sms,
    "document.file.finalize": _handle_document_finalize,
}


def _parse_payload(raw: Any) -> dict[str, Any]:
    return raw if isinstance(raw, dict) else json.loads(raw)


def _project_dispatch_message_status(
    conn, payload: dict[str, Any], outcome: str, provider_message_id: str | None, attempt_count: int
) -> None:
    dispatch_message_id = payload.get("dispatch_message_id")
    if dispatch_message_id is None:
        return

    from services.dispatch_data_service import update_dispatch_message_delivery

    delivery_status = {
        "delivered": "delivered",
        "retrying": "pending_delivery",
        "failed": "failed",
        "skipped": "skipped",
    }[outcome]
    update_dispatch_message_delivery(
        int(dispatch_message_id), conn=conn, delivery_status=delivery_status, provider_message_id=provider_message_id
    )

    # Phase 9 STEP 11: communication.delivery_status_changed, in the same
    # transaction as the delivery-status write. Keyed on
    # (outbox event id, attempt_count) rather than a flat id-only key -
    # attempt_count increments on each retry, so repeated 'retrying'
    # outcomes for the same outbox event still each get their own event
    # instead of colliding on ON CONFLICT DO NOTHING after the first.
    from realtime.events import publish_event

    publish_event(
        conn=conn,
        event_type="communication.delivery_status_changed",
        aggregate_type="dispatch_message",
        aggregate_id=str(dispatch_message_id),
        idempotency_key=f"communication.delivery_status_changed:{dispatch_message_id}:{attempt_count}",
        metadata={"delivery_status": delivery_status},
    )


def _project_document_status(
    conn, payload: dict[str, Any], outcome: str, provider_message_id: str | None, attempt_count: int
) -> None:
    document_id = payload.get("document_id")
    if document_id is None:
        return

    from repositories.document_repo import update_document_status

    status = {"delivered": "available", "retrying": "pending", "failed": "failed"}[outcome]
    update_document_status(conn, int(document_id), status=status)

    # Phase 9 STEP 12: document.available / document.failed - only for
    # the two terminal outcomes a client actually needs to react to
    # (STEP 8: "only implement events where the distinction is
    # meaningful" - a mid-retry 'pending' document isn't a state change a
    # UI needs a push notification for; it already shows "pending").
    if outcome not in ("delivered", "failed"):
        return

    from repositories.document_repo import get_document
    from realtime.events import publish_event

    document = get_document(conn, int(document_id))
    load_id = document.get("load_id") if document else None

    publish_event(
        conn=conn,
        event_type="document.available" if outcome == "delivered" else "document.failed",
        aggregate_type="document",
        aggregate_id=str(document_id),
        idempotency_key=f"document.{status}:{document_id}",
        metadata={k: v for k, v in {"load_id": load_id, "status": status}.items() if v is not None},
    )


# event_type -> projector(conn, payload, outcome, provider_message_id, attempt_count).
# Projects an outbox result onto the audit/domain row it accompanies, if
# the payload references one. Not every event_type has a corresponding
# row to update - a projector is only called when its event_type has one
# registered here.
_PROJECTORS: dict[str, Callable[[Any, dict[str, Any], str, str | None, int], None]] = {
    "driver_dispatch_sms": _project_dispatch_message_status,
    "document.file.finalize": _project_document_status,
}


def _project_delivery_status(
    conn, event_type: str, payload: dict[str, Any], outcome: str, provider_message_id: str | None, attempt_count: int
) -> None:
    projector = _PROJECTORS.get(event_type)
    if projector is not None:
        projector(conn, payload, outcome, provider_message_id, attempt_count)


# Event types whose handler needs files that exist only on the host that
# enqueued the event (DOC-FINALIZE-01, EI-EVID-01 D4): a document upload
# is staged on the app host's disk, so only that host can finalize it.
# The scheduled processor (scripts/process_outbox.py on a CI runner) skips
# these; the app host processes them itself - immediately after the
# upload commits, and by process_host_local_pending for recovery.
HOST_LOCAL_EVENT_TYPES: tuple[str, ...] = ("document.file.finalize",)


def process_one(
    *,
    only_event_types: tuple[str, ...] = (),
    exclude_event_types: tuple[str, ...] = (),
    owned_by: str | None = None,
    local_references_only: bool = False,
) -> dict[str, Any] | None:
    """Claim and process exactly one pending, due outbox event. Returns a
    small result dict for logging/observability, or None if nothing was
    claimable right now (an empty queue is not an error)."""
    with transaction() as conn:
        event = outbox_repo.claim_next_pending(
            conn,
            only_event_types=only_event_types,
            exclude_event_types=exclude_event_types,
            owned_by=owned_by,
            local_references_only=local_references_only,
        )
    if event is None:
        return None
    return _process_claimed(event)


def _this_storage_owner() -> str | None:
    from services.document_storage_service import storage_owner_id

    return storage_owner_id()


def process_event_by_key(idempotency_key: str) -> dict[str, Any] | None:
    """Process one specific pending host-local event now, in this process -
    one its own enqueuer just committed. Only an event owned by this
    host's storage root is claimed (DOC-FINALIZE-01-P2); None if it is not
    pending, not owned here, or this host has no valid storage identity."""
    owner = _this_storage_owner()
    if owner is None:
        return None
    with transaction() as conn:
        event = outbox_repo.claim_pending_by_key(conn, idempotency_key, owned_by=owner)
    if event is None:
        return None
    return _process_claimed(event)


def process_host_local_pending(*, max_events: int = 5, local_storage_only: bool = False) -> list[dict[str, Any]]:
    """Recovery on the host that owns host-local events: process up to
    max_events pending, due ones owned by this host's storage root (e.g. a
    finalize whose immediate attempt failed or was interrupted). Events of
    another owner, or with no owner, are never claimed here. Bounded so it
    never noticeably delays the request that triggers it.

    local_storage_only (ATTACH-DURABILITY-01): claim only events whose file
    goes to local storage. Upload-triggered recovery uses it: a remote
    upload attempted with what is left of a request's short budget could
    time out on slow but working storage and spend one of that older
    event's attempts on every upload. Remote events are left for explicit
    recovery (this function without the flag, or process_outbox.py
    --include-host-local-events), which runs with the full budget."""
    owner = _this_storage_owner()
    if owner is None:
        return []
    results = []
    for _ in range(max_events):
        result = process_one(
            only_event_types=HOST_LOCAL_EVENT_TYPES, owned_by=owner, local_references_only=local_storage_only
        )
        if result is None:
            break
        results.append(result)
    return results


def _result(event: dict[str, Any], outcome: str, error: str) -> dict[str, Any]:
    return {"id": event["id"], "event_type": event["event_type"], "outcome": outcome, "error": error}


def _process_claimed(event: dict[str, Any]) -> dict[str, Any]:
    """Run the handler for a claimed event and record its result. Every
    write is fenced by the claim's token: if this claim no longer owns the
    row (reclaimed and re-claimed, or already resolved), nothing is
    written and nothing is projected - outcome 'superseded'. The result
    and its projection commit in one transaction."""
    claim = {"claimed_at": event["claimed_at"], "attempt_count": event["attempt_count"]}
    handler = _EVENT_HANDLERS.get(event["event_type"])
    payload = _parse_payload(event["payload"])

    if handler is None:
        error = f"No handler registered for event_type={event['event_type']!r}."
        with transaction() as conn:
            recorded = outbox_repo.mark_failed(conn, event["id"], error=error, **claim)
        return _result(event, "failed" if recorded else "superseded", error)

    try:
        success, provider_message_id, error = handler(payload)
        # Sanitized here too, not just on the exception path below: a
        # handler's own returned failure string (e.g. a provider's raw
        # error response body) is not an exception's str() and so never
        # passes through sanitize_exception_message otherwise - every
        # write to outbox_events.last_error goes through this one choke
        # point regardless of which path produced the error text.
        error = sanitize_message(error) if error else error
    except SkipEvent as skip:
        # Terminal, deliberate non-delivery (e.g. SMS globally disabled) -
        # NOT a failure, NOT retried, and the run stays green (the CLI only
        # counts 'failed'). Still project the status/realtime so the UI shows
        # the event as skipped rather than stuck pending_delivery.
        with transaction() as conn:
            if not outbox_repo.mark_skipped(conn, event["id"], reason=skip.reason, **claim):
                return _result(event, "superseded", skip.reason)
            _project_delivery_status(conn, event["event_type"], payload, "skipped", None, event["attempt_count"])
        return _result(event, "skipped", skip.reason)
    except Exception as exc:  # noqa: BLE001 - a handler bug must not crash the whole processor loop
        success, provider_message_id, error = False, None, sanitize_exception_message(exc)

    with transaction() as conn:
        if success:
            recorded = outbox_repo.mark_delivered(conn, event["id"], provider_message_id=provider_message_id, **claim)
            outcome = "delivered"
        elif event["attempt_count"] + 1 >= MAX_ATTEMPTS:
            recorded = outbox_repo.mark_failed(conn, event["id"], error=error, **claim)
            outcome = "failed"
        else:
            recorded = outbox_repo.mark_retry(
                conn, event["id"], error=error, delay=_backoff_for(event["attempt_count"]), **claim
            )
            outcome = "retrying"
        if not recorded:
            return _result(event, "superseded", error)
        _project_delivery_status(
            conn, event["event_type"], payload, outcome, provider_message_id, event["attempt_count"]
        )

    return _result(event, outcome, error)


def process_pending(*, max_events: int = 50, include_host_local: bool = False) -> list[dict[str, Any]]:
    """Process up to max_events pending events, stopping early once
    nothing is claimable. This is the whole "processor" for this phase -
    no daemon, no scheduler loop (task scope explicitly avoids that,
    "a simple processor callable periodically is sufficient initially") -
    scripts/process_outbox.py calls this once per invocation; an
    operator/cron/Task Scheduler runs it periodically.

    Reclaims stale 'processing' events (see RECLAIM_STALE_AFTER) before
    claiming anything new - crash-window A's fix. An operator can still
    force a different threshold via `scripts/process_outbox.py
    --reclaim-stuck-minutes N` before this runs.

    Skips HOST_LOCAL_EVENT_TYPES; with include_host_local it then also
    processes those owned by this host's storage root (and no others). A
    stuck host-local event is still reclaimed here, back to 'pending', for
    its own host to pick up."""
    with transaction() as conn:
        outbox_repo.reclaim_stuck_processing(conn, older_than=RECLAIM_STALE_AFTER)

    results = []
    for _ in range(max_events):
        result = process_one(exclude_event_types=HOST_LOCAL_EVENT_TYPES)
        if result is None:
            break
        results.append(result)
    if include_host_local and len(results) < max_events:
        # Only events owned by this host's storage root (DOC-FINALIZE-01-P2).
        results += process_host_local_pending(max_events=max_events - len(results))
    return results
