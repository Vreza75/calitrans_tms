from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AssignmentRecord:
    id: int
    enrollment_id: int
    load_id: int
    planned_starts_at: str
    planned_ends_at: str
    appointment_at: str | None
    actual_start_at: str | None
    actual_end_at: str | None
    status: str
    decline_reason: str | None
    version: int
    created_at: str
    responded_at: str | None


@dataclass(frozen=True)
class CreateAssignmentResult:
    assignment_id: int
    enrollment_id: int
    status: str
    version: int


@dataclass(frozen=True)
class AssignmentTransitionResult:
    assignment_id: int
    status: str
    version: int
    changed: bool
    """changed=False means a duplicate/no-op call landed on a row already
    in the requested state - a clean idempotent result, not an error."""
