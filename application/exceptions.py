from __future__ import annotations


class ApplicationError(Exception):
    """Base class for errors application services raise deliberately.

    Callers (Streamlit pages, FastAPI routers) catch this instead of the
    application layer rendering UI errors or shaping HTTP responses itself.
    """


class NotFoundError(ApplicationError):
    """The requested work item, load, or draft does not exist."""


class ValidationError(ApplicationError):
    """Caller-supplied input failed validation before any write happened."""


class CommandFailedError(ApplicationError):
    """A business command could not complete; no partial write was made."""


class ConflictError(ApplicationError):
    """The command is well-formed but conflicts with current state (an
    invalid status transition, a duplicate, a stale expected-state check).
    Maps to HTTP 409 - distinct from ValidationError (422, bad input) and
    CommandFailedError (400, an unexpected failure)."""


class StaleVersionError(ConflictError):
    """LC-01B.2: the record changed after the operator opened or selected it
    (its version, status or assignment no longer matches what the request
    expected). Still a ConflictError and HTTP 409 - every existing handler
    keeps working - but the API marks it (details.reason = "stale_version")
    so a client can tell "refresh and look again" apart from a business
    refusal such as an invalid transition or a customer-authority decision."""

    reason = "stale_version"


class AuthorizationError(ApplicationError):
    """The authenticated actor does not have the business permission
    required for this command. Maps to HTTP 403 - distinct from a missing/
    invalid authentication credential (401), which api/auth.py's
    require_auth() already handles before a command ever runs. Raised by
    application.auth.permissions.require_permission(); callers (Streamlit
    pages, FastAPI routers) catch this the same way they catch
    NotFoundError/ValidationError - this module has no framework
    dependency and must never call st.error(), return an HTTP response, or
    otherwise assume who is catching it."""
