from __future__ import annotations

from pydantic import BaseModel


class LoginIn(BaseModel):
    email: str
    password: str


class LoginOut(BaseModel):
    token: str
    actor: str
    role: str


class MeOut(BaseModel):
    email: str
    display_name: str
    role: str
    permissions: list[str]
    owner_operator_workspace_visible: bool
    # Phase 10D-5D: the client needs to know these two to decide whether
    # to render the assignment dialog's planned-window/eligibility UI at
    # all - neither has any enforcement implication on its own (the
    # server enforces regardless), purely what the dialog shows.
    owner_operator_features_enabled: bool
    owner_operator_eligibility_enforced: bool
