from __future__ import annotations

from sqlalchemy import text

import db_client
from application.assignments.models import AssignmentRecord

_COLUMNS = (
    "id, enrollment_id, load_id, planned_starts_at, planned_ends_at, appointment_at, "
    "actual_start_at, actual_end_at, status, decline_reason, version, created_at, responded_at"
)


def _row_to_assignment(row) -> AssignmentRecord:
    return AssignmentRecord(
        id=row.id, enrollment_id=row.enrollment_id, load_id=row.load_id,
        planned_starts_at=str(row.planned_starts_at), planned_ends_at=str(row.planned_ends_at),
        appointment_at=str(row.appointment_at) if row.appointment_at is not None else None,
        actual_start_at=str(row.actual_start_at) if row.actual_start_at is not None else None,
        actual_end_at=str(row.actual_end_at) if row.actual_end_at is not None else None,
        status=row.status, decline_reason=row.decline_reason, version=row.version,
        created_at=str(row.created_at), responded_at=str(row.responded_at) if row.responded_at is not None else None,
    )


def get_assignment(assignment_id: int) -> AssignmentRecord | None:
    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        row = conn.execute(text(f"select {_COLUMNS} from driver_assignments where id = :id"), {"id": assignment_id}).first()
    return _row_to_assignment(row) if row is not None else None


def list_assignments_for_enrollment(enrollment_id: int) -> list[AssignmentRecord]:
    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        rows = conn.execute(
            text(f"select {_COLUMNS} from driver_assignments where enrollment_id = :id order by id desc"),
            {"id": enrollment_id},
        ).fetchall()
    return [_row_to_assignment(r) for r in rows]


def list_assignments_for_load(load_id: int) -> list[AssignmentRecord]:
    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        rows = conn.execute(
            text(f"select {_COLUMNS} from driver_assignments where load_id = :id order by id desc"),
            {"id": load_id},
        ).fetchall()
    return [_row_to_assignment(r) for r in rows]


def has_outstanding_assignment(enrollment_id: int) -> bool:
    """Used by application/enrollments/commands.py::end_enrollment's
    termination block (plan Sec2.4/Sec11.9) - a read-only existence check,
    the actual authoritative block is applied under a row lock inside
    end_enrollment's own transaction, not here."""
    with db_client.get_engine(db_client.get_secret("DATABASE_URL")).connect() as conn:
        rows = conn.execute(
            text(
                "select load_id from driver_assignments "
                "where enrollment_id = :id and status in ('Proposed','Accepted')"
            ),
            {"id": enrollment_id},
        ).fetchall()
    return bool(rows)
