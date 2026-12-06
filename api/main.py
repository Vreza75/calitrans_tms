from __future__ import annotations

import os
import re
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from db_client import DispatchDatabaseClient, read_df

from api.auth import MUTATE_OPERATIONS, READ_LOADS, require_role
from api.body_size_limit import RequestBodySizeLimitMiddleware
from api.errors import register_error_handlers
from api.routers import assignments, attachments, auth, compliance, drivers, enrollments, health, inbox, jobs, loads, work_items
from api.routers.loads import MAX_DOCUMENT_UPLOAD_BYTES

app = FastAPI(title="Calitrans TMS Integration API")

register_error_handlers(app)

# P1 fix: ingress-level ceiling on the document-upload route, enforced
# against actual streamed bytes before FastAPI's multipart parser ever
# runs (see api/body_size_limit.py) - a prior request this large would
# previously be fully parsed/spooled first and only rejected afterward
# by the route's own MAX_DOCUMENT_UPLOAD_BYTES check. Set well above
# MAX_DOCUMENT_UPLOAD_BYTES (the real per-file business limit, still
# enforced unchanged by api/routers/loads.py's own post-parse check) so
# this only guards against grossly oversized requests, not against a
# file that will earn its own precise 422 anyway.
_DOCUMENT_UPLOAD_INGRESS_CEILING_BYTES = MAX_DOCUMENT_UPLOAD_BYTES + 5 * 1024 * 1024

app.add_middleware(
    RequestBodySizeLimitMiddleware,
    max_bytes=_DOCUMENT_UPLOAD_INGRESS_CEILING_BYTES,
    # P1 fix: match the route structurally (any single non-slash
    # segment), not `\d+` - the `{load_id}` path parameter has no
    # `:int` path convertor, so Starlette's router matches any
    # non-slash segment and FastAPI/pydantic do the int coercion
    # afterward, accepting representations `\d+` doesn't (e.g. "+1",
    # "01"). Those reached the real route - and so must reach this
    # ingress gate - regardless of digit-only appearance.
    guarded_routes={("POST", re.compile(r"/api/v1/loads/[^/]+/documents"))},
)

# Phase 10 (Next.js web client) is the first real frontend consumer -
# restrict CORS to an explicit allowlist read from CORS_ALLOWED_ORIGINS
# (comma-separated) instead of "*", so an origin is added deliberately
# rather than the API defaulting open. Local dev: set
# CORS_ALLOWED_ORIGINS=http://localhost:3000 (see docs/architecture/
# WEB_CLIENT.md). allow_credentials=True is required for the browser to
# send the Authorization header cross-origin to the dev API port.
_allowed_origins = [origin.strip() for origin in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",") if origin.strip()]
if _allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH"],
        allow_headers=["*"],
    )

app.include_router(health.router, prefix="/api/v1")
app.include_router(auth.router, prefix="/api/v1")
app.include_router(auth.me_router, prefix="/api/v1")
app.include_router(work_items.router, prefix="/api/v1")
app.include_router(loads.router, prefix="/api/v1")
app.include_router(drivers.router, prefix="/api/v1")
app.include_router(enrollments.router, prefix="/api/v1")
app.include_router(compliance.router, prefix="/api/v1")
app.include_router(assignments.router, prefix="/api/v1")
app.include_router(attachments.router, prefix="/api/v1")
app.include_router(inbox.router, prefix="/api/v1")
app.include_router(jobs.router, prefix="/api/v1")


# ---------------------------------------------------------------------------
# Legacy endpoints (pre-Phase 1). Kept for backward compatibility with any
# existing caller of the unversioned API - do not add new functionality
# here. New work goes through /api/v1 (see api/routers/).
# ---------------------------------------------------------------------------


class LoadCreateRequest(BaseModel):
    type: str | None = "OTR Export"
    booking_number: str
    reference_number: str | None = None
    container_number: str | None = None
    customer: str | None = None
    port: str | None = None
    warehouse: str | None = None
    delivery_need_date: str | None = None
    document_cutoff: str | None = None
    dispatcher_notes: str | None = None


@app.get("/health", tags=["legacy"])
def health_legacy() -> dict[str, str]:
    """Legacy unversioned health check. Prefer GET /api/v1/health."""
    return {"status": "ok"}


@app.get("/loads", tags=["legacy"], dependencies=[Depends(require_role(*READ_LOADS))])
def list_loads_legacy(status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Legacy unversioned loads list. Prefer GET /api/v1/loads."""
    sql = "select * from loads"
    params: dict[str, Any] = {"limit": limit}

    if status:
        sql += " where status = :status"
        params["status"] = status

    sql += " order by updated_at desc limit :limit"

    return read_df(sql, params).to_dict(orient="records")


@app.post("/loads", tags=["legacy"], dependencies=[Depends(require_role(*MUTATE_OPERATIONS))])
def create_load_legacy(payload: LoadCreateRequest) -> dict[str, Any]:
    """Legacy unversioned load creation. Prefer POST /api/v1/work-items/{id}/create-load."""
    client = DispatchDatabaseClient()

    row_data = {
        "TYPE": payload.type,
        "Booking Number": payload.booking_number,
        "Reference Number": payload.reference_number,
        "Container Number": payload.container_number,
        "Customer": payload.customer,
        "Port": payload.port,
        "Warehouse": payload.warehouse,
        "Delivery Need Date": payload.delivery_need_date,
        "Document Cutoff": payload.document_cutoff,
        "Status": "New",
        "Dispatcher Notes": payload.dispatcher_notes,
    }

    try:
        created = client.add_row(row_data)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"id": created.id, "booking_number": payload.booking_number}
