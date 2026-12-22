# services/document_storage_service.py

from __future__ import annotations

"""Phase 6B: staged, atomic file storage for document attachments.

ATTACH-DURABILITY-01: uploads are still staged on this host's disk; the
final copy goes to the backend named by its reference
(services/object_storage.py) - local disk by default, or a private
Supabase Storage bucket when DOCUMENT_STORAGE_BACKEND=supabase.

Original storage assumption (see docs/architecture/DOCUMENT_LIFECYCLE.md's
"Storage architecture" section for the full analysis - NOT assumed
durable, explicitly flagged): local disk, one directory
(config.DOCUMENT_STORAGE_DIR), a single filesystem. Path.rename is only
atomic when source and destination share a filesystem, which nesting the
staging subdirectory under the same storage root guarantees. Whether
that directory itself survives an app restart/redeploy on this
project's actual deployment target is NOT verified in this pass - see
the docs file.

Framework-neutral - no Streamlit import. Paired with
repositories/document_repo.py (the documents-row side) and the
'document.file.finalize' outbox event handler in
services/outbox_processor.py (the actual move-the-file side, run
asynchronously/retryably by the same outbox infrastructure Phase 6 built
for SMS).
"""

import hashlib
import os
import re
import time
import uuid
from pathlib import Path

from config import DOCUMENT_STORAGE_DIR
from services import object_storage

_STAGING_SUBDIR = ".staging"


def _storage_root() -> Path:
    root = Path(DOCUMENT_STORAGE_DIR)
    root.mkdir(parents=True, exist_ok=True)
    return root


_OWNER_FILE = ".storage_owner"
_OWNER_PATTERN = re.compile(r"[0-9a-f]{32}")


def storage_owner_id() -> str | None:
    """This storage root's stable identity (DOC-FINALIZE-01-P2): a random
    id written once into the root itself, so every process using the same
    root shares it, and a different root - another host, or this host's
    disk after it was wiped - gets a different one. Staged files exist
    only in their own root, so only its owner may finalize them.

    Created by hard-linking a fully written temporary file into place, so
    the file never exists half-written and concurrent first calls agree on
    one id. Returns None - fail closed, nothing host-local is processed or
    enqueued - if the file cannot be created or read, or does not hold
    exactly one id."""
    root = _storage_root()
    path = root / _OWNER_FILE
    if not path.exists():
        candidate = root / f"{_OWNER_FILE}.{uuid.uuid4().hex}.tmp"
        try:
            candidate.write_text(uuid.uuid4().hex)
            os.link(candidate, path)
        except FileExistsError:
            pass  # another process created it first; use theirs
        except OSError:
            return None
        finally:
            candidate.unlink(missing_ok=True)
    try:
        value = path.read_text().strip()
    except OSError:
        return None
    return value if _OWNER_PATTERN.fullmatch(value) else None


def _staging_dir() -> Path:
    """The staging folder, created if needed. Refused if it is a symlink
    (staged bytes must stay inside the storage root)."""
    staging = _storage_root() / _STAGING_SUBDIR
    staging.mkdir(parents=True, exist_ok=True)
    if staging.is_symlink() or not staging.is_dir():
        raise object_storage.InvalidReference("The staging folder is not a plain folder inside the storage root.")
    return staging


_STAGING_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\.staging")


def _staging_name(staging_relative_path: str) -> str:
    """The bare file name of a staging reference, which must be exactly
    "<_STAGING_SUBDIR>/<plain name>.staging" (stage_upload uses 32 hex
    characters); no other folder, no separators, no dot-names."""
    parts = str(staging_relative_path).replace("\\", "/").split("/")
    if len(parts) != 2 or parts[0] != _STAGING_SUBDIR or not _STAGING_NAME.fullmatch(parts[1]):
        raise object_storage.InvalidReference("Staging reference is outside the staging folder - refusing it.")
    return parts[1]


def _read_staged(staging_relative_path: str) -> bytes | None:
    """The staged bytes, or None if there is no staged file. Opened
    relative to the staging folder without following symlinks, and only
    a plain regular file with a single link is accepted - so a symlink or
    hard link to bytes outside the storage root, or a staging folder
    swapped for a symlink, is refused rather than published."""
    name = _staging_name(staging_relative_path)
    try:
        staging = _staging_dir()
        fd = object_storage.open_regular_file(staging, name, os.O_RDONLY)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        links = os.fstat(handle.fileno()).st_nlink
        if links > 1:
            raise object_storage.InvalidReference("The staged file has other links - refusing it.")
        if links == 0:
            return None  # removed meanwhile by an overlapping attempt that stored it; the stored object decides
        return handle.read()


def _remove_staged(staging_relative_path: str) -> None:
    """Delete a staged file (never through a symlinked staging folder)."""
    name = _staging_name(staging_relative_path)
    staging = _storage_root() / _STAGING_SUBDIR
    if staging.is_symlink():
        return
    (staging / name).unlink(missing_ok=True)


def discard_staged_upload(staging_relative_path: str) -> None:
    """LC-01B.1-P2-02: remove one request's staged file after its write
    transaction failed, so nothing can ever finalize it. Same path rules as
    _remove_staged (only a plain "<.staging>/<name>.staging" reference, never
    through a symlinked staging folder); committed objects and other
    requests' staged files are never touched. Never raises, so it cannot
    hide the failure that triggered it - a file it could not remove is left
    for reclaim_orphaned_staging_files."""
    try:
        _remove_staged(staging_relative_path)
    except Exception as exc:  # noqa: BLE001 - see docstring
        import logging

        logging.getLogger(__name__).warning("could not discard staged upload (%s)", type(exc).__name__)


def _sanitize_original_filename(raw_name: str) -> str:
    """Metadata only - never used to build a filesystem path on its own
    (see stage_upload's final_storage_key, which always prefixes a
    generated token first). Path(...).name already strips any leading
    directory component using forward-slash separators (recognized on
    both POSIX and Windows) - "../../secret.txt" -> "secret.txt",
    "folder/file.pdf" -> "file.pdf". This adds defense in depth against
    the residual edge cases .name doesn't fully normalize: a bare "."
    or ".." (POSIX may return ".." itself for input "..") and any
    backslash-containing name (a literal, inert character on POSIX, but
    rejected outright here rather than relied upon to stay inert)."""
    name = Path(raw_name or "").name
    if not name or name in {".", ".."} or "/" in name or "\\" in name:
        return "upload"
    return name


def stage_upload(uploaded_file, *, load_id: int) -> tuple[str, str, str, str]:
    """Write `uploaded_file`'s bytes to a staging path with a globally
    unique name - never the user-supplied filename, which is not a safe
    or collision-free storage identifier on its own (two uploads with
    the same original filename to the same load must not silently
    overwrite each other's stored bytes, which the pre-Phase-6B
    `load_{id}_{filename}` scheme could do).

    Returns (staging_relative_path, final_storage_key,
    sanitized_original_filename, checksum) - both path/key are relative
    to DOCUMENT_STORAGE_DIR (portable across a redeploy that changes the
    absolute root)."""
    original_filename = _sanitize_original_filename(uploaded_file.name)
    token = uuid.uuid4().hex

    uploaded_file.seek(0)
    data = uploaded_file.read()
    checksum = hashlib.sha256(data).hexdigest()

    staging_name = f"{token}.staging"
    fd = object_storage.open_regular_file(_staging_dir(), staging_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)

    # ATTACH-DURABILITY-01: the stored reference names its backend
    # (services/object_storage.py); local keeps the existing key format.
    final_storage_key = object_storage.new_reference(
        local_key=f"load_{load_id}_{token}_{original_filename}",
        safe_stem=f"load_{int(load_id)}_{token}",
        original_filename=original_filename,
    )

    return str(Path(_STAGING_SUBDIR) / staging_name), final_storage_key, original_filename, checksum


def ensure_storage_available() -> None:
    """Fail closed before any write: raises object_storage.StorageError if
    the configured default backend cannot be used."""
    if object_storage.configured_backend() == object_storage.SUPABASE:
        object_storage.supabase_store()


def content_type_for(filename: str) -> str:
    return _CONTENT_TYPES.get(Path(filename or "").suffix.lower(), "application/octet-stream")


_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
}


def finalize(*, staging_relative_path: str, final_storage_key: str, expected_checksum: str) -> tuple[bool, str]:
    """Store a staged upload at its final reference - the
    'document.file.finalize' outbox event handler
    (services/outbox_processor.py) calls this. Returns (success, error);
    error is "" on success.

    Idempotent and never overwrites (ATTACH-DURABILITY-01):
    - An object already at the reference counts as success only if its
      checksum matches; a different object is refused and left untouched.
    - Otherwise the staged bytes, checked against expected_checksum, are
      stored with put_if_absent - which never overwrites, locally (hard
      link) or in Supabase (x-upsert false). "Already exists" (an
      overlapping attempt, or this attempt's lost response) and an upload
      whose every response was lost are both resolved by reading the
      stored object back and verifying its checksum.
    - The staged file is deleted only after the stored object is
      confirmed, including when an earlier attempt had already stored it.
    - If the staged file is gone - an overlapping attempt, or an earlier
      attempt that stored the object and was interrupted before its
      result was recorded - the stored object decides.
    - Staged files are read without following symlinks; a symlink, hard
      link or symlinked staging folder is refused.
    All of it runs within object_storage.FINALIZE_BUDGET_SECONDS, or a
    tighter deadline set by the caller. Storage errors and an exhausted
    budget are returned as failures, so the outbox retries."""
    root = _storage_root()
    try:
        with object_storage.deadline(object_storage.FINALIZE_BUDGET_SECONDS):
            store, key = object_storage.resolve_reference(final_storage_key, local_root=root)
            existing = store.get(key)
            if existing is not None:
                return _confirmed(existing, expected_checksum, staging_relative_path)
            data = _read_staged(staging_relative_path)
            if data is None:
                existing = store.get(key)
                if existing is not None:
                    return _confirmed(existing, expected_checksum, staging_relative_path)
                return False, f"Staged file not found: {staging_relative_path}"
            if hashlib.sha256(data).hexdigest() != expected_checksum:
                return False, "The staged file does not match its recorded checksum - refusing to store it."
            try:
                stored_now = store.put_if_absent(key, data, content_type=content_type_for(key)) == "created"
            except object_storage.StorageError as upload_error:
                # Ambiguous: the upload may have been stored with every
                # response lost. Read it back if there is time left.
                try:
                    readback = store.get(key)
                except object_storage.StorageError:
                    readback = None
                if readback is None:
                    return False, str(upload_error)
                return _confirmed(readback, expected_checksum, staging_relative_path)
            if not stored_now:
                stored = store.get(key)
                if stored is None:
                    return False, "Storage reported an existing object that could not be read back."
                return _confirmed(stored, expected_checksum, staging_relative_path)
            _remove_staged(staging_relative_path)
            return True, ""
    except object_storage.StorageError as exc:
        return False, str(exc)


def _confirmed(stored: bytes, expected_checksum: str, staging_relative_path: str) -> tuple[bool, str]:
    """Verify a stored object; on success the staged copy is redundant and
    is removed (P3-01), otherwise it is kept and the object left alone."""
    outcome = _verify_stored(stored, expected_checksum)
    if outcome[0]:
        _remove_staged(staging_relative_path)
    return outcome


def _verify_stored(data: bytes, expected_checksum: str) -> tuple[bool, str]:
    """Success only if the stored bytes have the expected checksum; a
    different object is refused and left untouched."""
    if hashlib.sha256(data).hexdigest() == expected_checksum:
        return True, ""
    return False, "A file already exists at the final path with a different checksum - refusing to overwrite."


class DocumentIntegrityError(object_storage.StorageError):
    """Stored bytes do not match the document's recorded checksum."""


def read_document_bytes(reference: str, *, expected_checksum: str | None) -> bytes | None:
    """The stored bytes for a document reference, from the backend the
    reference names (not the current default). None if nothing is stored
    there. Verified against expected_checksum when the row has one (rows
    from before Phase 6B have none). Raises object_storage.StorageError
    (InvalidReference, StorageNotConfigured, DocumentIntegrityError, or
    unavailable)."""
    store, key = object_storage.resolve_reference(reference, local_root=_storage_root())
    data = store.get(key)
    if data is not None and expected_checksum and hashlib.sha256(data).hexdigest() != expected_checksum:
        raise DocumentIntegrityError("The stored document does not match its recorded checksum.")
    return data


def reclaim_orphaned_staging_files(*, older_than_hours: int = 24) -> int:
    """Sweep the staging directory for files older than the threshold -
    a document whose DB transaction never committed (so no outbox event
    exists to finalize it) leaves its staged file here forever otherwise.
    Not run automatically; an operator/cron invokes this deliberately,
    same pattern as repositories.outbox_repo.reclaim_stuck_processing.

    24h default is well beyond the outbox processor's own maximum
    retry-exhaustion time (5 attempts, capped 1h backoff each - a few
    hours worst case), so this does not race a finalize event that is
    still legitimately retrying."""
    cutoff = time.time() - older_than_hours * 3600
    removed = 0
    for path in _staging_dir().glob("*.staging"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed
