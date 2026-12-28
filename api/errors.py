from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from application.exceptions import (
    AuthorizationError,
    CommandFailedError,
    ConflictError,
    NotFoundError,
    StaleVersionError,
    ValidationError,
)
from utils.error_sanitizer import sanitize_message

logger = logging.getLogger("api.errors")


def _envelope(status_code: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    """Consistent error shape for every error response this API returns -
    application errors, FastAPI's own validation/HTTPException errors, and
    the catch-all 500 all go through this so a client never has to branch
    on which layer raised the error.

    `message` is sanitized here rather than at each raise site: this is
    the one choke point every error response passes through, so it is the
    single place credential material (a DSN password, a bearer token) is
    guaranteed to be stripped before reaching a client - regardless of
    which layer's exception text produced it."""
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": sanitize_message(message), "details": details or {}}},
    )


def _stale_details(exc: StaleVersionError) -> dict:
    """LC-01B.2-P2-CLOSURE: which record's revision was stale, so a client
    holding two (a work item and its target load) refreshes the right one."""
    from application.common.versions import DRAFT_CHANGED, WORK_ITEM_CHANGED

    message = str(exc)
    record = "work_item" if message == WORK_ITEM_CHANGED else "order_draft" if message == DRAFT_CHANGED else "load"
    return {"reason": StaleVersionError.reason, "record": record}


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(NotFoundError)
    async def _not_found(request: Request, exc: NotFoundError) -> JSONResponse:
        return _envelope(404, "NOT_FOUND", str(exc))

    @app.exception_handler(ValidationError)
    async def _validation(request: Request, exc: ValidationError) -> JSONResponse:
        return _envelope(422, "VALIDATION_ERROR", str(exc))

    @app.exception_handler(ConflictError)
    async def _conflict(request: Request, exc: ConflictError) -> JSONResponse:
        # LC-01B.2: a stale version is still 409 CONFLICT, marked so clients
        # can show "refreshed - review and try again" only for it.
        details = _stale_details(exc) if isinstance(exc, StaleVersionError) else None
        return _envelope(409, "CONFLICT", str(exc), details)

    @app.exception_handler(AuthorizationError)
    async def _authorization(request: Request, exc: AuthorizationError) -> JSONResponse:
        # Phase 10C: no endpoint had actually exercised this path before -
        # every existing route's require_role() set happened to exactly
        # match its underlying command's require_permission() grant, so
        # AuthorizationError never reached this far. Phase 10C's document
        # upload endpoint is the first route whose role gate (READ_LOADS,
        # includes Accounting) is deliberately broader than another new
        # endpoint's gate, making this the first real path to this
        # exception - per its own docstring, it maps to 403, not FastAPI's
        # default 500 fallback.
        return _envelope(403, "FORBIDDEN", str(exc))

    @app.exception_handler(CommandFailedError)
    async def _command_failed(request: Request, exc: CommandFailedError) -> JSONResponse:
        return _envelope(400, "COMMAND_FAILED", str(exc))

    @app.exception_handler(RequestValidationError)
    async def _request_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Malformed/missing request fields (Pydantic body validation) -
        # FastAPI's default shape is {"detail": [...]}; normalized to the
        # same envelope as every other error here.
        return _envelope(422, "VALIDATION_ERROR", "Request validation failed.", {"errors": exc.errors()})

    @app.exception_handler(HTTPException)
    async def _http_exception(request: Request, exc: HTTPException) -> JSONResponse:
        # Covers 401/403 from api/auth.py's require_auth()/require_role()
        # (raised as plain HTTPException) and any other explicit
        # HTTPException in the codebase - same envelope, not FastAPI's
        # default {"detail": ...}.
        code = {401: "UNAUTHENTICATED", 403: "FORBIDDEN"}.get(exc.status_code, "HTTP_ERROR")
        return _envelope(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # Never echo the raw exception (database errors can contain
        # connection strings, table/column names, or query fragments) back
        # to a client - log it server-side and return a generic message.
        logger.exception("Unhandled API error on %s %s", request.method, request.url.path)
        return _envelope(500, "INTERNAL_ERROR", "An internal error occurred.")
