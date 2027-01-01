"""Legacy scheduled Inbox evidence. Only the server sees these references."""
from __future__ import annotations

import hashlib
import json
import re

from services import object_storage as storage

PREFIX = "inbox-v1:"
_REFERENCE = re.compile(r"inbox-v1:([a-z0-9._-]+)/([0-9a-f]{64})/([0-9a-f]{64})")
UNAVAILABLE = "Inbox attachment unavailable or failed integrity verification."


def _private_store() -> storage.SupabaseObjectStore:
    store = storage.supabase_store()
    store.require_private_bucket()
    return store


def _binding(message_id: str, item: dict) -> str:
    # Same logical part and bytes across retries, distinct even for identical
    # bytes in different messages. No mailbox or filename in object keys.
    fields = [message_id, item["attachment_index"], item["original_filename"],
              item["source_mime_part_id"], item["content_type"], item["content_sha256"]]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def validate(item: dict, message_id: str) -> None:
    match = _REFERENCE.fullmatch(str(item.get("file_path") or ""))
    if (not match or not message_id or item.get("source_message_id") != message_id
            or item.get("inbox_evidence_version", 1) != 1
            or item.get("content_sha256") != match[3]
            or any(k not in item for k in ("attachment_index", "original_filename", "source_mime_part_id", "content_type"))
            or _binding(message_id, item) != match[2]):
        raise storage.InvalidReference(UNAVAILABLE)


def _verified(store: storage.ObjectStore, key: str, digest: str) -> bytes:
    data = store.get(key)
    if not data or hashlib.sha256(data).hexdigest() != digest:
        raise storage.StorageError(UNAVAILABLE)
    return data


def read(reference: str) -> bytes:
    match = _REFERENCE.fullmatch(reference)
    if not match:
        raise storage.InvalidReference(UNAVAILABLE)
    with storage.deadline(25):
        store = _private_store()
        if store.bucket != match[1]:
            raise storage.InvalidReference(UNAVAILABLE)
        return _verified(store, "inbox-v1/" + match[2], match[3])


def persist(message: dict, message_id: str) -> list[dict]:
    """No enqueue until every part has been read back from private storage."""
    parts = message.get("attachments") or []
    if not parts:
        return []
    if storage.configured_backend() != storage.SUPABASE:
        raise storage.StorageNotConfigured("Inbox attachments require private shared storage.")
    saved = []
    with storage.deadline(25):
        store = _private_store()
        for index, part in enumerate(parts, 1):
            data = part.get("content")
            if not isinstance(data, bytes) or not data or part.get("size_bytes", len(data)) != len(data):
                raise storage.StorageError(UNAVAILABLE)
            digest = hashlib.sha256(data).hexdigest()
            name = str(part.get("filename") or f"attachment_{index}")
            item = {
                "attachment_index": index, "original_filename": name, "filename": name,
                "content_type": str(part.get("content_type") or "application/octet-stream"),
                "source_mime_part_id": str(part.get("content_id") or part.get("part_id") or index),
                "source_message_id": message_id, "content_sha256": digest, "size_bytes": len(data),
            }
            binding = _binding(message_id, item)
            key = "inbox-v1/" + binding
            try:
                store.put_if_absent(key, data)
            except storage.StorageError:
                # A lost acknowledgement is safe only with exact readback.
                pass
            _verified(store, key, digest)
            item["file_path"] = f"{PREFIX}{store.bucket}/{binding}/{digest}"
            saved.append(item)
    return saved


def restore(items: list[dict], message_id: str, count: int) -> list[dict]:
    """Rehydrate in memory. Never trust derived parser fields in the queue."""
    if type(count) is not int or not isinstance(items, list) or len(items) != count:
        raise storage.InvalidReference(UNAVAILABLE)
    if not items:
        return []
    from services.operations_attachment_service import describe_attachment

    saved = []
    with storage.deadline(30):
        for index, item in enumerate(items, 1):
            validate(item, message_id)
            if item["attachment_index"] != index:
                raise storage.InvalidReference(UNAVAILABLE)
            data = read(item["file_path"])
            if len(data) != item["size_bytes"]:
                raise storage.InvalidReference(UNAVAILABLE)
            parsed = describe_attachment(
                content=data, filename=item["original_filename"], message_id=message_id,
                attachment_index=index, content_type=item["content_type"], reference=item["file_path"],
            )
            parsed["inbox_evidence_version"] = 1
            parsed["original_filename"] = item["original_filename"]
            parsed["source_mime_part_id"] = item["source_mime_part_id"]
            saved.append(parsed)
    return saved
