from __future__ import annotations

from fastapi import APIRouter, Depends

from api.auth import require_auth
from api.schemas.assignments import (
    AssignmentOut,
    AssignmentTransitionOut,
    AssignmentVersionIn,
    DeclineAssignmentIn,
)
from application.assignments.commands import (
    accept_assignment,
    cancel_assignment,
    decline_assignment,
    release_assignment,
)
from application.assignments.queries import list_assignments_for_enrollment, list_assignments_for_load
from application.auth.models import AuthenticatedActor
from application.auth.permissions import Permission, require_permission

router = APIRouter(tags=["assignments"])


@router.get("/loads/{load_id}/assignments", response_model=list[AssignmentOut])
def list_load_assignments_endpoint(load_id: int, actor: AuthenticatedActor = Depends(require_auth)) -> list[AssignmentOut]:
    require_permission(actor, Permission.DISPATCH_TRANSITION)
    return [AssignmentOut.from_domain(a) for a in list_assignments_for_load(load_id)]


@router.get("/enrollments/{enrollment_id}/assignments", response_model=list[AssignmentOut])
def list_enrollment_assignments_endpoint(enrollment_id: int, actor: AuthenticatedActor = Depends(require_auth)) -> list[AssignmentOut]:
    require_permission(actor, Permission.DISPATCH_TRANSITION)
    return [AssignmentOut.from_domain(a) for a in list_assignments_for_enrollment(enrollment_id)]


@router.post("/assignments/{assignment_id}/accept", response_model=AssignmentTransitionOut)
def accept_assignment_endpoint(
    assignment_id: int, payload: AssignmentVersionIn, actor: AuthenticatedActor = Depends(require_auth)
) -> AssignmentTransitionOut:
    result = accept_assignment(actor=actor, assignment_id=assignment_id, **payload.model_dump())
    return AssignmentTransitionOut(**result.__dict__)


@router.post("/assignments/{assignment_id}/decline", response_model=AssignmentTransitionOut)
def decline_assignment_endpoint(
    assignment_id: int, payload: DeclineAssignmentIn, actor: AuthenticatedActor = Depends(require_auth)
) -> AssignmentTransitionOut:
    result = decline_assignment(actor=actor, assignment_id=assignment_id, **payload.model_dump())
    return AssignmentTransitionOut(**result.__dict__)


@router.post("/assignments/{assignment_id}/cancel", response_model=AssignmentTransitionOut)
def cancel_assignment_endpoint(
    assignment_id: int, payload: AssignmentVersionIn, actor: AuthenticatedActor = Depends(require_auth)
) -> AssignmentTransitionOut:
    result = cancel_assignment(actor=actor, assignment_id=assignment_id, **payload.model_dump())
    return AssignmentTransitionOut(**result.__dict__)


@router.post("/assignments/{assignment_id}/release", response_model=AssignmentTransitionOut)
def release_assignment_endpoint(
    assignment_id: int, payload: AssignmentVersionIn, actor: AuthenticatedActor = Depends(require_auth)
) -> AssignmentTransitionOut:
    result = release_assignment(actor=actor, assignment_id=assignment_id, **payload.model_dump())
    return AssignmentTransitionOut(**result.__dict__)
