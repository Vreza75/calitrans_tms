"""LC-01B.1 test support: synthetic human sessions and current accounts.

Human operational commands (application.auth.current.authorize_current)
refuse anything that is not a human session, and re-read the caller's
account inside the command's transaction. Tests therefore:

* build actors with origin "human_session" (human_actor), never relying
  on a development-mode bypass (there is none);
* for unit tests with a mocked database, register synthetic accounts in an
  AccountDirectory, which stands in for repositories.user_repo.
  lock_current_account (the `accounts` fixture in tests/conftest.py);
* for API tests, present a real signed session token for a synthetic
  account (AccountDirectory.session_headers), or a fixture static token
  where the test is about static-token behaviour.

Integration tests against a disposable database create real app_users
rows instead (see tests/integration/operations_inbox).
"""
from __future__ import annotations

from typing import Any

from application.auth.models import ORIGIN_HUMAN_SESSION, AuthenticatedActor, Role

TEST_SESSION_SECRET = "lc01b1-synthetic-test-secret-not-a-credential"


def human_actor(actor: str, role: Role) -> AuthenticatedActor:
    return AuthenticatedActor(actor=actor, role=role, origin=ORIGIN_HUMAN_SESSION)


class AccountDirectory:
    """Synthetic app_users rows for mocked-database unit tests."""

    def __init__(self, monkeypatch) -> None:
        self._monkeypatch = monkeypatch
        self.accounts: dict[str, dict[str, Any]] = {}
        self.lookups: list[str] = []
        from repositories import user_repo

        monkeypatch.setattr(user_repo, "lock_current_account", self._lock_current_account)

    def _lock_current_account(self, conn, email: str) -> dict[str, Any] | None:
        self.lookups.append(email)
        row = self.accounts.get(str(email).lower())
        return dict(row) if row else None

    def add(self, email: str, role: Role | str, *, active: bool = True) -> None:
        role_value = getattr(role, "value", role)
        self.accounts[email.lower()] = {"id": len(self.accounts) + 1, "email": email, "role": role_value,
                                        "is_active": active}

    def register(self, *actors: AuthenticatedActor) -> None:
        """Give each actor a current account: active, holding its session role."""
        for actor in actors:
            self.add(actor.actor, actor.role)

    def human(self, email: str, role: Role, *, active: bool = True,
              current_role: Role | str | None = None) -> AuthenticatedActor:
        """A human session for `email` holding `role`, with a current account
        (by default active and holding the same role)."""
        self.add(email, current_role if current_role is not None else role, active=active)
        return human_actor(email, role)

    def session_headers(self, email: str, role: Role, **kwargs) -> dict[str, str]:
        """A signed session token, as POST /api/v1/auth/login issues, for a
        synthetic account."""
        from application.auth.session_tokens import issue_session_token

        self._monkeypatch.setenv("SESSION_SECRET_KEY", TEST_SESSION_SECRET)
        actor = self.human(email, role, **kwargs)
        return {"Authorization": f"Bearer {issue_session_token(actor)}"}


SYNTHETIC_ADMIN = "synthetic-admin@calitrans.test"


def session_client(accounts: AccountDirectory, *, email: str = SYNTHETIC_ADMIN, role: Role = Role.ADMIN,
                   **client_kwargs):
    """A FastAPI TestClient signed in as a synthetic account (replaces the
    removed API_AUTH_DEV_MODE bypass in route tests)."""
    from fastapi.testclient import TestClient

    from api.main import app

    return TestClient(app, headers=accounts.session_headers(email, role), **client_kwargs)
