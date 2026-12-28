"""LC-01B.2 / M-02: mandatory row-revision contracts for state-updating commands.

A row revision is the BIGINT `row_revision` that PostgreSQL maintains on
`loads`, `order_intake` (work items) and `order_intake_drafts`
(database/row_revision_migration.sql): set on insert, +1 on every update,
by a trigger no application code can bypass. It replaces the former
`updated_at` / `review_status` version tokens (LC-01B.2-P2-CLOSURE, P2-01):
a timestamp repeats inside one transaction and a status can return to an
earlier value (ABA); a revision does neither.

A command receives the revision the operator saw when they opened or
selected the record and compares it inside its own write transaction - by a
guarded UPDATE (`... and row_revision = :expected`) or under the row lock it
already takes - BEFORE any no-op filtering, audit row, communication, domain
event or outbox write (P2-04). A mismatch is StaleVersionError (409) and the
whole transaction rolls back. Matching current state is never proof that an
earlier request succeeded.

See docs/architecture/M02_ROW_REVISIONS.md.
"""
from __future__ import annotations

import numbers
import re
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

BIGINT_MAX = 2**63 - 1
_CANONICAL = re.compile(r"^[1-9][0-9]{0,18}$")


def _required_message(field: str, subject: str) -> str:
    return (
        f"{field} is required: send the row revision of {subject} you opened, so that a change made "
        "since then is refused instead of overwritten."
    )


def require_revision(value: Any, *, field: str = "expected_row_revision", subject: str = "this load") -> int:
    """The caller's expected row revision as an exact int, or
    ValidationError (422). Accepts an integer (including numpy/pandas integer
    scalars from a Streamlit frame) or a canonical decimal string; refuses
    missing values, booleans, floats (possibly rounded), non-canonical
    spellings and values outside 1..2^63-1."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValidationError(_required_message(field, subject))
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be an integer row revision.")
    if isinstance(value, numbers.Integral):
        revision = int(value)
    elif isinstance(value, str) and _CANONICAL.fullmatch(value):
        revision = int(value)
    else:
        try:  # pandas NA / NaT and the like: a missing value
            if value != value:
                raise ValidationError(_required_message(field, subject))
        except ValidationError:
            raise
        except Exception:  # noqa: BLE001 - an uncomparable value is not a revision
            pass
        raise ValidationError(f"{field} must be a positive integer row revision (a canonical decimal string).")
    if not 1 <= revision <= BIGINT_MAX:
        raise ValidationError(f"{field} must be between 1 and 2^63 - 1.")
    return revision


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


_TABLES = {
    "load": ("loads", "Load {id} not found.", LOAD_CHANGED),
    "work_item": ("order_intake", "Work item {id} not found.", WORK_ITEM_CHANGED),
}


def lock_at_revision(conn, kind: str, row_id: int, expected: Any, *, share: bool = False,
                     field: str = "expected_row_revision") -> int:
    """Lock one load or work-item row in the caller's transaction and refuse
    unless its row_revision still equals `expected` (NotFoundError if the
    row does not exist). Returns the current revision. `share=True` takes
    FOR SHARE for a command that reads but does not write that row."""
    from sqlalchemy import text

    table, not_found, changed = _TABLES[kind]
    expected_revision = require_revision(expected, field=field, subject=f"this {kind.replace('_', ' ')}")
    row = conn.execute(
        text(f"select row_revision from {table} where id = :id{row_lock(conn, 'share' if share else 'update')}"),
        {"id": int(row_id)},
    ).first()
    if row is None:
        raise NotFoundError(not_found.format(id=row_id))
    if int(row[0]) != expected_revision:
        raise StaleVersionError(changed)
    return int(row[0])


def lock_load_at_revision(conn, load_id: int, expected: Any, *, share: bool = False,
                          field: str = "expected_row_revision") -> int:
    return lock_at_revision(conn, "load", load_id, expected, share=share, field=field)


def lock_work_item_at_revision(conn, work_item_id: int, expected: Any, *,
                               field: str = "expected_row_revision") -> int:
    return lock_at_revision(conn, "work_item", work_item_id, expected, field=field)
