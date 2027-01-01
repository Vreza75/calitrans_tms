"""Reusable object storage for TMS-owned files (ATTACH-DURABILITY-01).

Stores and reads opaque bytes under validated keys. It knows nothing about
documents, email, parsing or business rules - callers decide what to store
and when. Two backends:

- LocalObjectStore: a directory on this host (DOCUMENT_STORAGE_DIR). The
  default, and the only backend for references created before this change.
- SupabaseObjectStore: a private Supabase Storage bucket over its REST API,
  using `requests` (already a dependency) with explicit timeouts and
  bounded retries.

Both offer the same two operations, and both never overwrite:
- put_if_absent(key, data) -> "created" | "exists"
- get(key) -> bytes, or None if there is no object

A stored reference names where its bytes live, independent of the current
default backend:
- local:     a key inside DOCUMENT_STORAGE_DIR, e.g. "load_7_<hex>_pod.pdf" (unchanged
             format), or a legacy root-prefixed path ("storage/load_documents/load_7_pod.pdf")
- supabase:  "supabase:<bucket>/<key>", e.g. "supabase:tms-documents/documents/load_7_<hex>_pod.pdf"
resolve_reference() validates a reference and refuses any location other
than the configured storage root or the configured bucket.

The Supabase secret key authorizes the service_role (full project access,
bypassing row-level security) - it does not confine access to one bucket.
This module therefore enforces the bucket and key prefix itself; the key
must stay server-side and is never logged or returned.
"""

from __future__ import annotations

import os
import re
import stat
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Protocol
from urllib.parse import quote, urlsplit

LOCAL = "local"
SUPABASE = "supabase"
SUPABASE_PREFIX = "supabase:"
SUPABASE_KEY_PREFIX = "documents/"

_SUPABASE_KEY = re.compile(r"documents/[A-Za-z0-9][A-Za-z0-9._-]{0,200}")
_BUCKET = re.compile(r"[a-z0-9][a-z0-9._-]{2,62}")
_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,10}")


class StorageError(Exception):
    """Storage failed or is unavailable. Messages never contain keys,
    URLs with credentials, or file content."""


class StorageNotConfigured(StorageError):
    """The selected or referenced backend is not configured here."""


class InvalidReference(StorageError):
    """A stored reference is malformed or points outside the configured
    storage locations."""


class StorageDeadlineExceeded(StorageError):
    """The wall-clock budget for this storage work ran out. Retryable."""


# --- wall-clock budget ------------------------------------------------------------
#
# Every network attempt's timeouts and the backoff between attempts are
# taken from one shared deadline, and no attempt or backoff starts once it
# is (nearly) spent. requests' read timeout applies to each socket read, so
# a single transfer that keeps making progress (a trickling response or a
# slow upload) can still run past the deadline; retries and backoff cannot.
# _clock is module-level so tests can drive it deterministically.

_clock: Callable[[], float] = time.monotonic
FINALIZE_BUDGET_SECONDS = 60.0  # one finalize when no caller set a tighter budget
_MIN_ATTEMPT_SECONDS = 1.0  # do not start a network attempt with less than this left
_current_deadline: ContextVar["Deadline | None"] = ContextVar("object_storage_deadline", default=None)


class Deadline:
    def __init__(self, seconds: float):
        self.expires_at = _clock() + float(seconds)

    def remaining(self) -> float:
        return self.expires_at - _clock()


@contextmanager
def deadline(seconds: float) -> Iterator[Deadline]:
    """Run the enclosed storage work within `seconds` - or within an
    enclosing deadline if that one ends sooner."""
    own = Deadline(seconds)
    outer = _current_deadline.get()
    active = outer if outer is not None and outer.expires_at <= own.expires_at else own
    token = _current_deadline.set(active)
    try:
        yield active
    finally:
        _current_deadline.reset(token)


# Directory-relative, no-follow opens (openat + O_NOFOLLOW) where the
# platform supports them: a path component swapped for a symlink between
# validation and use is refused by the kernel, not by a separate check.
SAFE_OPEN = hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and os.open in os.supports_dir_fd


def open_regular_file(directory: Path, name: str, flags: int = 0, mode: int = 0o600) -> int:
    """Open `name` directly inside `directory` without following a
    symlink at `name`. Returns a file descriptor. Raises FileNotFoundError
    if absent, InvalidReference if it is a symlink or not a regular file.
    The caller closes the descriptor."""
    if "/" in name or "\\" in name or name in ("", ".", ".."):
        raise InvalidReference("Not a plain file name.")
    if SAFE_OPEN:
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                fd = os.open(name, flags | os.O_NOFOLLOW, mode, dir_fd=dir_fd)
            except FileNotFoundError:
                raise
            except OSError:  # ELOOP (symlink) and friends
                raise InvalidReference("Storage path is a symlink or not a regular file.") from None
        finally:
            os.close(dir_fd)
    else:  # best effort where openat/O_NOFOLLOW are unavailable (e.g. Windows development)
        path = Path(directory) / name
        if path.is_symlink():
            raise InvalidReference("Storage path is a symlink.")
        fd = os.open(path, flags | getattr(os, "O_BINARY", 0), mode)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise InvalidReference("Storage path is not a regular file.")
    return fd


class ObjectStore(Protocol):
    def put_if_absent(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str: ...

    def get(self, key: str) -> bytes | None: ...


# --- local -------------------------------------------------------------------------

class LocalObjectStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        """The file a key names, accepted only if it resolves to a visible
        file directly inside the storage root. Accepts the current key
        format (a file name) and the legacy formats - the root-prefixed
        path the pre-Phase-6B uploader stored, relative or absolute - but
        never staging files, the owner file, subfolders or anything
        outside the root."""
        if not key or "\x00" in key:
            raise InvalidReference("Empty or malformed local storage reference.")
        root = self.root.resolve()
        raw = Path(key)
        candidates = [raw] if raw.is_absolute() else [root / raw, Path.cwd() / raw]
        for candidate in candidates:
            path = candidate.resolve()
            if path.parent == root and not path.name.startswith("."):
                return path
        raise InvalidReference("Local storage reference resolves outside the storage root.")

    def put_if_absent(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str:
        """Write a complete temporary file, then hard-link it into place:
        the link fails if anything exists at the key, so nothing is ever
        overwritten and a reader never sees a partial file. Both names
        are used relative to the root's descriptor without following
        symlinks."""
        self.root.mkdir(parents=True, exist_ok=True)
        final = self._path(key)
        directory = final.parent
        temp = f".{uuid.uuid4().hex}.tmp"
        try:
            fd = open_regular_file(directory, temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            if SAFE_OPEN and os.link in os.supports_dir_fd:
                dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.link(temp, final.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd, follow_symlinks=False)
                finally:
                    os.close(dir_fd)
            else:
                os.link(directory / temp, final)
        except FileExistsError:
            return "exists"
        except InvalidReference:
            raise
        except OSError as exc:
            raise StorageError(f"Local storage write failed ({type(exc).__name__}).") from None
        finally:
            (directory / temp).unlink(missing_ok=True)
        return "created"

    def get(self, key: str) -> bytes | None:
        path = self._path(key)
        try:
            fd = open_regular_file(path.parent, path.name, os.O_RDONLY)
        except FileNotFoundError:
            return None
        except InvalidReference:
            raise
        except OSError as exc:
            raise StorageError(f"Local storage read failed ({type(exc).__name__}).") from None
        with os.fdopen(fd, "rb") as handle:
            return handle.read()


# --- Supabase ---------------------------------------------------------------------

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


@dataclass
class SupabaseObjectStore:
    """Private bucket over the Storage REST API. The secret key is sent in
    the `apikey` header and, unchanged, as the Bearer token (Supabase
    accepts a secret key there only when both values match)."""

    base_url: str
    bucket: str
    secret_key: str
    timeout: tuple[float, float] = (5.0, 30.0)  # (connect, read) seconds
    max_attempts: int = 3
    backoff_seconds: tuple[float, ...] = (0.5, 1.0)
    session: object = None  # anything with .request(); defaults to the requests module
    sleep: Callable[[float], None] = time.sleep

    def _url(self, *parts: str) -> str:
        return f"{self.base_url.rstrip('/')}/storage/v1/object/" + "/".join(parts)

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"apikey": self.secret_key, "Authorization": f"Bearer {self.secret_key}"}
        headers.update(extra or {})
        return headers

    def _request(self, method: str, url: str, **kwargs):
        """Bounded retries on connection errors, timeouts, 429 and 5xx; every
        other response is returned to the caller. Never follows a redirect
        (the credentials must not reach another origin) - a 3xx is refused.
        Each attempt's timeouts and each backoff come out of the active
        deadline (see deadline()). Raises StorageError when attempts or
        time run out."""
        import requests

        http = self.session or requests
        budget = _current_deadline.get()
        last = "no attempt made"
        for attempt in range(self.max_attempts):
            timeout = self.timeout
            if budget is not None:
                left = budget.remaining()
                if left < _MIN_ATTEMPT_SECONDS:
                    raise StorageDeadlineExceeded(f"Document storage time budget ran out ({last}).")
                # per-wait limits fit in what is left (a trickling transfer can still overrun)
                timeout = (min(self.timeout[0], left * 0.2), min(self.timeout[1], left * 0.8))
            try:
                response = http.request(method, url, timeout=timeout, allow_redirects=False, **kwargs)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last = type(exc).__name__
            else:
                if 300 <= response.status_code < 400:
                    raise StorageError(
                        f"Document storage answered with a redirect (HTTP {response.status_code}); it was not followed."
                    )
                if response.status_code not in _RETRYABLE_STATUS:
                    return response
                last = f"HTTP {response.status_code}"
            if attempt + 1 < self.max_attempts:
                pause = self.backoff_seconds[min(attempt, len(self.backoff_seconds) - 1)]
                if budget is not None and budget.remaining() - pause < _MIN_ATTEMPT_SECONDS:
                    raise StorageDeadlineExceeded(f"Document storage time budget ran out ({last}).")
                self.sleep(pause)
        raise StorageError(f"Document storage is unavailable ({last} after {self.max_attempts} attempts).")

    @staticmethod
    def _says(response, *needles: str) -> bool:
        text = (response.text or "").lower()
        return any(n in text for n in needles)

    def require_private_bucket(self) -> None:
        """Refuse public buckets and missing or ambiguous metadata."""
        response = self._request("GET", f"{self.base_url.rstrip('/')}/storage/v1/bucket/{self.bucket}",
                                 headers=self._headers())
        try:
            info = response.json() if response.status_code == 200 else None
        except ValueError:
            info = None
        if not isinstance(info, dict) or info.get("id") != self.bucket or info.get("public") is not False:
            raise StorageNotConfigured("Cannot confirm a private storage bucket.")

    def put_if_absent(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str:
        """Upload with x-upsert false. "exists" when an object is already at
        the key - including one this same call created on an earlier
        attempt whose response was lost (the caller verifies its bytes)."""
        response = self._request(
            "POST",
            self._url(self.bucket, quote(key, safe="/")),
            data=data,
            headers=self._headers({"Content-Type": content_type, "x-upsert": "false"}),
        )
        if 200 <= response.status_code < 300:
            return "created"
        if response.status_code == 409 or (
            response.status_code == 400 and self._says(response, "already exists", "duplicate")
        ):
            return "exists"
        raise StorageError(f"Document storage refused the upload (HTTP {response.status_code}).")

    def get(self, key: str) -> bytes | None:
        response = self._request(
            "GET", self._url("authenticated", self.bucket, quote(key, safe="/")), headers=self._headers()
        )
        if response.status_code == 200:
            return response.content
        if response.status_code == 404 or (
            response.status_code == 400 and self._says(response, "not_found", "not found")
        ):
            return None
        raise StorageError(f"Document storage read failed (HTTP {response.status_code}).")


# --- configuration and references -------------------------------------------------

def configured_backend() -> str:
    """DOCUMENT_STORAGE_BACKEND: 'local' (default) or 'supabase'. Anything
    else is a configuration error, never a silent fallback."""
    from config import get_secret

    value = (get_secret("DOCUMENT_STORAGE_BACKEND", LOCAL) or LOCAL).strip().lower()
    if value not in (LOCAL, SUPABASE):
        raise StorageNotConfigured("DOCUMENT_STORAGE_BACKEND must be 'local' or 'supabase'.")
    return value


def configured_bucket() -> str:
    from config import get_secret

    bucket = (get_secret("DOCUMENT_STORAGE_BUCKET", "") or "").strip()
    if not _BUCKET.fullmatch(bucket):
        raise StorageNotConfigured("DOCUMENT_STORAGE_BUCKET is missing or invalid.")
    return bucket


def supabase_store() -> SupabaseObjectStore:
    """The configured bucket's store. Fails closed if any setting is
    missing; the error never names the secret's value."""
    from config import get_secret

    bucket = configured_bucket()
    origin = storage_origin(get_secret("SUPABASE_URL", "") or "")
    secret_key = (get_secret("SUPABASE_STORAGE_SECRET_KEY", "") or "").strip()
    if not secret_key:
        raise StorageNotConfigured("Supabase document storage is not configured (SUPABASE_STORAGE_SECRET_KEY).")
    return SupabaseObjectStore(base_url=origin, bucket=bucket, secret_key=secret_key)


_HOST_LABEL = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)")


def storage_origin(url: str) -> str:
    """SUPABASE_URL reduced to a bare HTTPS origin ("https://host[:port]").
    Refuses anything else - no other scheme, no credentials, no path
    beyond "/", no query or fragment, a syntactically valid host name and
    port - so the storage key is only ever sent to that one origin."""
    try:
        parts = urlsplit((url or "").strip())
        port = parts.port
    except ValueError:
        raise StorageNotConfigured("SUPABASE_URL is not a valid HTTPS origin.") from None
    host = (parts.hostname or "").lower()
    valid = (
        parts.scheme == "https"
        and host
        and len(host) <= 253
        and all(_HOST_LABEL.fullmatch(label) for label in host.split("."))
        and parts.username is None
        and parts.password is None
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
        and (port is None or 0 < port < 65536)
    )
    if not valid:
        raise StorageNotConfigured("SUPABASE_URL is not a valid HTTPS origin.")
    return f"https://{host}" + (f":{port}" if port is not None else "")


def new_reference(*, local_key: str, safe_stem: str, original_filename: str) -> str:
    """The reference a new object gets under the current default backend.
    Local keeps the existing key format unchanged (local_key). Supabase
    gets an ASCII-only generated key (safe_stem plus the original file's
    extension when it is a plain one); the original name lives in
    documents.filename, not in the key."""
    if configured_backend() == SUPABASE:
        extension = Path(original_filename).suffix
        key = f"{SUPABASE_KEY_PREFIX}{safe_stem}{extension.lower() if _EXTENSION.fullmatch(extension) else ''}"
        if not _SUPABASE_KEY.fullmatch(key):
            raise InvalidReference("Generated storage key is not a safe name.")
        return f"{SUPABASE_PREFIX}{configured_bucket()}/{key}"
    return local_key


def resolve_reference(reference: str, *, local_root: Path) -> tuple[ObjectStore, str]:
    """(store, key) for a stored reference, decided by the reference itself
    - never by the current default backend - so existing documents stay
    readable after the default changes. Refuses anything outside the
    configured storage root or the configured bucket and key prefix."""
    if not isinstance(reference, str) or not reference:
        raise InvalidReference("Empty storage reference.")
    if reference.startswith(SUPABASE_PREFIX):
        bucket, _, key = reference[len(SUPABASE_PREFIX):].partition("/")
        if not _BUCKET.fullmatch(bucket) or not _SUPABASE_KEY.fullmatch(key):
            raise InvalidReference("Malformed Supabase storage reference.")
        if bucket != configured_bucket():
            raise InvalidReference("Storage reference names a bucket other than the configured one.")
        return supabase_store(), key
    store = LocalObjectStore(local_root)
    store._path(reference)  # containment check: raises InvalidReference
    return store, reference
