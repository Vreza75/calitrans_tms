from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from api.auth import READ_OPERATIONS, require_role
from api.schemas.identifiers import BigIntIdIn
from application.attachments.queries import get_attachment_bytes

router = APIRouter(
    prefix="/attachments",
    tags=["attachments"],
    dependencies=[Depends(require_role(*READ_OPERATIONS))],
)


@router.get("/{attachment_ref}/content")
def get_attachment_content(attachment_ref: str, work_item_id: Annotated[BigIntIdIn, Query()]) -> Response:
    """Reads attachment bytes - the only place in the API that touches
    attachment content. attachment_ref is an opaque token (see
    application/work_items/queries.py attachment_ref()), resolved back to
    a server file path internally; the path itself is never accepted from
    or returned to the client."""
    from services import inbox_evidence, object_storage

    try:
        content, meta = get_attachment_bytes(work_item_id, attachment_ref)
    except (object_storage.StorageError, OSError):
        raise HTTPException(status_code=503, detail=inbox_evidence.UNAVAILABLE) from None
    media_type = (meta.content_type or "").split(";", 1)[0].strip().lower()
    inline = media_type in {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "text/plain"}
    disposition = "inline" if inline else "attachment"
    filename = re.sub(r"[^A-Za-z0-9._ -]+", "_", meta.filename)[:150] or "attachment"
    return Response(
        content=content,
        media_type=media_type if re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", media_type) else "application/octet-stream",
        headers={
            "Content-Disposition": f'{disposition}; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
