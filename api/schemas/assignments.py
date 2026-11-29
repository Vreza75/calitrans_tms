from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from application.assignments.models import AssignmentRecord


class AssignmentOut(BaseModel):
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

    @classmethod
    def from_domain(cls, a: AssignmentRecord) -> "AssignmentOut":
        return cls(**a.__dict__)


class AssignmentTransitionOut(BaseModel):
    assignment_id: int
    status: str
    version: int
    changed: bool


class DeclineAssignmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    decline_reason: str


class AssignmentVersionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
