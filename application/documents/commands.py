# application/documents/commands.py

from __future__ import annotations

"""Document-attachment mutation command - reused by both
pages_app/documents.py and pages_app/dispatch_board.py, which previously
each called DispatchDatabaseClient().attach_file_to_row() directly with
no authorization check at all.

Phase 6B (see docs/architecture/DOCUMENT_LIFECYCLE.md): the pre-existing
flow wrote the uploaded file to local disk storage BEFORE inserting the
`documents` row - a crash between those two steps left an orphaned file
on disk with no DB record pointing to it. Fixed here with the same
staged-write + atomic-rename + outbox pattern Phase 6 built for SMS:
require_permission runs first (before any staging/write - an
unauthorized actor produces zero staged file, zero DB row, zero outbox
event); the upload is staged to a temp path and checksummed
(services/document_storage_service.py::stage_upload); a `documents` row
is inserted with status='pending' and a 'document.file.finalize' outbox
event enqueued, both in one transaction; services/outbox_processor.py
finalizes the file (atomic rename) and flips status to 'available' only
once that succeeds - the DB never claims a document is available before
its file is actually there.

DOC-FINALIZE-01 (EI-EVID-01 D4): the staged file exists only on the host
that ran this command, so this same host finalizes it, right after the
commit (services/outbox_processor.py::process_event_by_key, same handler
and status projection as before). The scheduled outbox runner skips
document finalize events (HOST_LOCAL_EVENT_TYPES); a finalize that could
not complete here is retried by the next upload on this host
(process_host_local_pending) or by an operator on this host. The event
carries this storage root's owner id, and only that owner may claim it
(DOC-FINALIZE-01-P2); without a valid owner id the upload is refused
before anything is written.

DispatchDatabaseClient.attach_file_to_row() (db_client.py) is
deliberately NOT touched or reused here - it remains exactly as it was,
still used only by the confirmed-dead pages_app/documents.py::
render_pdf_intake path (see tests/test_direct_mutation_scanner.py's
allowlist) - per this repo's dead-code-caution rule, that path is not
migrated because it has no live caller to protect."""

from typing import Any

from application.auth.models import AuthenticatedActor
from application.auth.current import authorize_current
from application.auth.permissions import Permission, require_permission


def attach_load_document(*, actor: AuthenticatedActor, load_id: int, uploaded_file: Any, source: str = "streamlit") -> int:
    """Returns the new document's id (status='pending' until the outbox
    processor finalizes it - see this module's docstring)."""
    require_permission(actor, Permission.DOCUMENT_ATTACH)

    from db_client import transaction
    from repositories.document_repo import insert_pending_document
    from repositories.outbox_repo import enqueue_outbox_event
    from application.exceptions import CommandFailedError
    from services.document_storage_service import discard_staged_upload, stage_upload, storage_owner_id

    # LC-01B.1 / P2-02: refuse a non-current account before touching storage
    # at all - storage_owner_id() can create the persistent storage-owner
    # marker and the storage root. The authoritative check repeats inside
    # the write transaction below.
    with transaction() as conn:
        authorize_current(conn, actor, Permission.DOCUMENT_ATTACH)

    # Fail closed before any write: an event with no valid owner could
    # never be finalized by anyone (DOC-FINALIZE-01-P2).
    storage_owner = storage_owner_id()
    if storage_owner is None:
        raise CommandFailedError("Document storage is not available on this server; the upload was not saved.")
    # ATTACH-DURABILITY-01: the configured backend must be usable too.
    from services.document_storage_service import ensure_storage_available
    from services.object_storage import StorageError

    try:
        ensure_storage_available()
    except StorageError:
        raise CommandFailedError("Document storage is not configured on this server; the upload was not saved.") from None

    staging_path, final_storage_key, original_filename, checksum = stage_upload(uploaded_file, load_id=load_id)

    # P2-02: if the write transaction fails before its commit is attempted
    # (it cannot open, or the authoritative account check, the document
    # insert or the outbox enqueue fails), nothing was committed and nothing
    # can ever finalize this request's staged file, so it is removed - only
    # this request's own, uniquely named file. A failure in the commit itself
    # is ambiguous (it may have committed) and keeps the file for
    # finalization/recovery, as before.
    committing = False
    try:
        with transaction() as conn:
            authorize_current(conn, actor, Permission.DOCUMENT_ATTACH)
            document_id = insert_pending_document(
                conn,
                load_id=load_id,
                document_type="load_pdf",
                filename=original_filename,
                file_path=final_storage_key,
                source=source,
                checksum=checksum,
            )

            # One finalize attempt per document row, keyed on the row's own
            # id - unlike the SMS event's content+time-window key, a document
            # row is inherently a single, unique logical event (a fresh
            # attach always gets a fresh row via a fresh command call), so
            # there's no equivalent "legitimate resend of the same content"
            # ambiguity to guard against.
            enqueue_outbox_event(
                conn=conn,
                event_type="document.file.finalize",
                aggregate_type="document",
                aggregate_id=str(document_id),
                payload={
                    "document_id": document_id,
                    "staging_path": staging_path,
                    "final_storage_key": final_storage_key,
                    "checksum": checksum,
                    "storage_owner": storage_owner,
                },
                idempotency_key=f"document_finalize:{document_id}",
                actor=actor.actor,
            )
            committing = True  # leaving the block commits
    except BaseException:
        if not committing:
            discard_staged_upload(staging_path)
        raise

    _finalize_on_this_host(document_id)
    return document_id


# ATTACH-DURABILITY-01: wall-clock budget for the finalize work done inside
# the upload request (the user is waiting). Storage timeouts, retries and
# backoff come out of it (services/object_storage.deadline). After the new
# upload, older events are recovered only if their file goes to local
# storage, and only while at least RECOVERY_MIN_SECONDS remain. Older
# remote (supabase:) events are never retried from inside an upload: on
# slow but working storage a shortened attempt could time out and spend
# one of their attempts on every upload. They keep their attempts for
# explicit owner-scoped recovery, which has the full budget.
SYNC_FINALIZE_BUDGET_SECONDS = 20.0
RECOVERY_MIN_SECONDS = 10.0
RECOVERY_MAX_EVENTS = 5


def _finalize_on_this_host(document_id: int) -> None:
    """Finalize the just-committed upload here, where its staged file is,
    then recover up to RECOVERY_MAX_EVENTS earlier local-storage events
    while the budget allows. Never raises: the upload is already committed, and a
    document left 'pending' is recoverable (see the module docstring). A
    finalize cut short by the budget is an ordinary retryable failure."""
    import logging

    from services import object_storage
    from services.outbox_processor import process_event_by_key, process_host_local_pending

    try:
        with object_storage.deadline(SYNC_FINALIZE_BUDGET_SECONDS) as budget:
            process_event_by_key(f"document_finalize:{document_id}")
            for _ in range(RECOVERY_MAX_EVENTS):
                if budget.remaining() < RECOVERY_MIN_SECONDS:
                    break
                if not process_host_local_pending(max_events=1, local_storage_only=True):
                    break
    except Exception as exc:  # noqa: BLE001 - see docstring
        logging.getLogger(__name__).warning(
            "document finalize deferred for document_id=%s (%s)", document_id, type(exc).__name__
        )
