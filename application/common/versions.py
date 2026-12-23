"""LC-01B.2: mandatory version tokens for state-updating commands.

A version token is the `updated_at` value the operator's screen showed when
they opened or selected the record (loads and order drafts; both columns are
maintained by a trigger on every update). It is opaque: it is compared only
for equality, by PostgreSQL, inside the write's own transaction - never
parsed, ordered or reformatted by the application. A mismatch means someone
else's write landed since the operator looked, so the command is refused
(ConflictError -> 409) with nothing written. Matching current state is never
treated as proof that an earlier request succeeded: a stale version is
refused even if the record already looks the way the request wants it.

See docs/architecture/LC_01A_COMMAND_BOUNDARY.md, section 3.
"""
from __future__ import annotations

from typing import Any

from application.exceptions import NotFoundError, StaleVersionError, ValidationError

LOAD_CHANGED = (
    "This load was changed by someone else since you opened it. "
    "Refresh to see its current state, then try again."
)
DRAFT_CHANGED = (
    "This order draft was changed by someone else since you opened it. "
    "Refresh to see its current state, then try again."
)
WORK_ITEM_CHANGED = (
    "This work item was changed by someone else since you opened it. "
    "Refresh to see its current state, then try again."
)


def missing(value: Any) -> bool:
    """None, a blank string, or a pandas NaT (which is not equal to itself)."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    try:
        return bool(value != value)
    except Exception:  # noqa: BLE001 - an uncomparable value is not a usable token
        return True


def require_version(value: Any, *, field: str = "expected_updated_at", subject: str = "this load") -> Any:
    """The caller's version token, or ValidationError (422) when it is
    missing. Commands that change state must say which version they saw."""
    if missing(value):
        raise ValidationError(
            f"{field} is required: send the version of {subject} you opened, so that a change made "
            "since then is refused instead of overwritten."
        )
    return value


def require_expected(value: Any, *, field: str, subject: str = "this load") -> str:
    """A required expected-state string (it may be empty, e.g. an unassigned
    driver), or ValidationError when the caller did not send one."""
    if value is None:
        raise ValidationError(
            f"{field} is required: send the value of {subject} you opened, so that a change made since "
            "then is refused instead of overwritten."
        )
    return str(value)


def row_lock(conn, mode: str = "update") -> str:
    """`for update` / `for share` on PostgreSQL; nothing on SQLite (used only
    by unit tests, which run single-connection)."""
    return "" if conn.dialect.name == "sqlite" else f" for {mode}"


def version_param(conn) -> str:
    """The bound expected-version parameter, cast to timestamptz on
    PostgreSQL so the comparison is between two exact instants."""
    return ":expected" if conn.dialect.name == "sqlite" else "cast(:expected as timestamptz)"


def lock_load_at_version(conn, load_id: int, expected_updated_at: Any, *, share: bool = False) -> None:
    """Lock the load row in the caller's transaction and refuse unless its
    version still equals `expected_updated_at` (NotFoundError if the load
    does not exist). `share=True` takes FOR SHARE for commands that read but
    do not write the load (linking a work item to it)."""
    from sqlalchemy import text

    require_version(expected_updated_at)
    row = conn.execute(
        text(
            f"select (updated_at = {version_param(conn)}) as is_current "
            f"from loads where id = :id{row_lock(conn, 'share' if share else 'update')}"
        ),
        {"id": int(load_id), "expected": expected_updated_at},
    ).first()
    if row is None:
        raise NotFoundError(f"Load {load_id} not found.")
    if not row[0]:
        raise StaleVersionError(LOAD_CHANGED)
