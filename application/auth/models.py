# application/auth/models.py

from __future__ import annotations

"""Canonical role/principal model shared by the FastAPI bearer-token layer
(api/auth.py) and the Streamlit session layer (ui_components/auth_gate.py).
Framework-neutral: no streamlit, no fastapi import here - both callers
depend on this module, not on each other.
"""

from dataclasses import dataclass
from enum import Enum


class Role(str, Enum):
    DISPATCHER = "dispatcher"
    MANAGER = "manager"
    ACCOUNTING = "accounting"
    ADMIN = "admin"


# LC-01B.1: how an actor was authenticated. Only a human session - a
# password login against app_users, carried by a signed session token or the
# Streamlit session - can run human operational commands. A static API token
# is never a human session, even if its configured actor name matches an
# active account; an actor built without an explicit origin fails closed.
ORIGIN_HUMAN_SESSION = "human_session"
ORIGIN_STATIC_TOKEN = "static_token"
ORIGIN_UNSPECIFIED = "unspecified"


@dataclass(frozen=True)
class AuthenticatedActor:
    """A resolved identity: who they are (actor - an email for human
    sessions), what role they claimed when authenticated (role), how they
    were authenticated (origin) and, for a human session, the immutable
    app_users.id of the account that signed in (account_id). Human commands
    re-read that exact account (application.auth.current); the role here is
    historical, and the email is never used to find the account, so a
    deleted account's session cannot be revived by reusing its email."""

    actor: str
    role: Role
    origin: str = ORIGIN_UNSPECIFIED
    account_id: int | None = None

    @property
    def is_human_session(self) -> bool:
        return self.origin == ORIGIN_HUMAN_SESSION
