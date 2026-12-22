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


def synthetic_account_id(email: str) -> int:
    """A stable app_users.id for a synthetic test account, derived from its
    email (LC-01B.1-P2-01: sessions are bound to an account id). Kept well
    above the ids a fresh serial sequence hands out, so it never collides
    with accounts tests create through create_user()."""
    import zlib

    return 1_000_000 + zlib.crc32(email.strip().lower().encode("utf-8")) % 1_000_000_000


def provision_synthetic_account(conn, email: str, role: str, *, active: bool = True) -> int:
    """Create or reset the real app_users row for a synthetic test actor on a
    disposable database, with the id human_actor() gives that actor. The
    single place tests insert explicit account ids: it also raises the id
    sequence to at least that id (never lowering it), so accounts created
    later (create_user, login fixtures) still get the highest ids - tests
    that look up "the account just created" by id keep working in any order
    when suites share a database - and can never collide with a synthetic
    id. Any other row holding this email is removed first."""
    from sqlalchemy import text

    account_id = synthetic_account_id(email)
    conn.execute(text("delete from app_users where lower(email) = lower(:email) and id <> :id"),
                 {"email": email, "id": account_id})
    conn.execute(text("""
        insert into app_users (id, email, display_name, password_hash, role, is_active)
        values (:id, :email, :email, 'not-a-login-hash', :role, :active)
        on conflict (id) do update set email = excluded.email, role = excluded.role,
            is_active = excluded.is_active
    """), {"id": account_id, "email": email, "role": role, "active": active})
    conn.execute(text("""
        select setval(pg_get_serial_sequence('app_users', 'id'),
                      greatest((select last_value from app_users_id_seq), :id))
    """), {"id": account_id})
    return account_id


def human_actor(actor: str, role: Role, account_id: int | None = None) -> AuthenticatedActor:
    return AuthenticatedActor(actor=actor, role=role, origin=ORIGIN_HUMAN_SESSION,
                              account_id=synthetic_account_id(actor) if account_id is None else account_id)


class AccountDirectory:
    """Synthetic app_users rows for mocked-database unit tests, found - like
    the real repository - by account id, never by email."""

    def __init__(self, monkeypatch) -> None:
        self._monkeypatch = monkeypatch
        self.accounts: dict[int, dict[str, Any]] = {}
        self.lookups: list[int] = []
        from repositories import user_repo

        monkeypatch.setattr(user_repo, "lock_current_account", self._lock_current_account)

    def _lock_current_account(self, conn, account_id: int) -> dict[str, Any] | None:
        self.lookups.append(account_id)
        row = self.accounts.get(int(account_id))
        return dict(row) if row else None

    def add(self, email: str, role: Role | str, *, active: bool = True, account_id: int | None = None) -> int:
        role_value = getattr(role, "value", role)
        account_id = synthetic_account_id(email) if account_id is None else account_id
        self.accounts[account_id] = {"id": account_id, "email": email, "role": role_value, "is_active": active}
        return account_id

    def remove(self, account_id: int) -> None:
        self.accounts.pop(account_id, None)

    def register(self, *actors: AuthenticatedActor) -> None:
        """Give each actor a current account: active, holding its session role."""
        for actor in actors:
            self.add(actor.actor, actor.role, account_id=actor.account_id)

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
