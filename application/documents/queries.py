# application/documents/queries.py

from __future__ import annotations

"""Authorized read of a load document's stored bytes (ATTACH-DURABILITY-01).

The only place that returns document content. It checks, in order: the
actor may view loads; the document exists and belongs to the requested
load (otherwise NotFound, so another load's documents are not revealed);
the document is 'available'; then reads the bytes from the backend its
stored reference names and verifies them against the recorded checksum.
The reference itself is never returned.
"""

import logging
from dataclasses import dataclass

from application.auth.models import AuthenticatedActor
from application.auth.permissions import Permission, require_permission
from application.exceptions import CommandFailedError, ConflictError, NotFoundError

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DocumentContent:
    document_id: int
    filename: str
    content_type: str
    data: bytes


def get_load_document_content(*, actor: AuthenticatedActor, load_id: int, document_id: int) -> DocumentContent:
    require_permission(actor, Permission.LOAD_VIEW)

    from db_client import transaction
    from repositories.document_repo import get_document
    from services import object_storage
    from services.document_storage_service import (
        DocumentIntegrityError,
        content_type_for,
        read_document_bytes,
    )

    with transaction() as conn:
        document = get_document(conn, int(document_id))
    if document is None or int(document["load_id"]) != int(load_id):
        raise NotFoundError("Document not found for this load.")
    if (document.get("status") or "available") != "available":
        raise ConflictError("This document is not available yet.")

    try:
        data = read_document_bytes(document["file_path"], expected_checksum=document.get("checksum"))
    except DocumentIntegrityError:
        _log.error("document content failed its checksum check: document_id=%s", document_id)
        raise CommandFailedError("The stored document failed its integrity check.") from None
    except object_storage.StorageError as exc:
        _log.warning("document content unavailable: document_id=%s (%s)", document_id, type(exc).__name__)
        raise CommandFailedError("The document could not be read from storage.") from None
    if data is None:
        raise NotFoundError("The document file is not available on this server.")

    filename = document.get("filename") or "document"
    return DocumentContent(
        document_id=int(document_id), filename=filename, content_type=content_type_for(filename), data=data
    )
