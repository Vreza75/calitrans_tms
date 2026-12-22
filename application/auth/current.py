"""LC-01B.1: current-account authorization for human operational commands.

A session's role is historical (a signed token lives 12 hours; a Streamlit
session lives until sign-out). Every human command therefore re-reads the
caller's account inside its own transaction, before its first operational
write, and fails closed when the actor is not a human session, the account
is missing or disabled, or its CURRENT role lacks the permission.

The account row - found by the session's immutable account id, never by
email (LC-01B.1-P2-01) - is share-locked (repositories.user_repo.lock_current_account)
so a concurrent disable or role change waits for the command to commit, and a
command that starts after the change sees it.

Service work (system:* actors such as system:inbox-scheduler, worker and
outbox processors) never passes through here: it runs through its own
dedicated entry points with their own guards, and cannot call these commands.
"""
from __future__ import annotations

from typing import Any

from application.auth.models import AuthenticatedActor, Role
from application.auth.permissions import ROLE_PERMISSIONS, Permission, require_permission
from application.exceptions import AuthorizationError

NOT_HUMAN_SESSION = "This operation requires a signed-in user session."
SESSION_NOT_BOUND = "Your session is no longer valid. Sign in again."
ACCOUNT_NOT_AUTHORIZED = "Your account is not currently authorized for this operation."


def role_has_permission(role: Any, permission: Permission) -> bool:
    """Whether a role value (an app_users.role string or a Role) currently
    grants `permission`. Unknown roles grant nothing."""
    try:
        return permission in ROLE_PERMISSIONS.get(Role(str(getattr(role, "value", role))), frozenset())
    except ValueError:
        return False


def current_account(conn, actor: AuthenticatedActor) -> dict[str, Any]:
    """The caller's current, active account, share-locked in `conn`'s
    transaction. Raises AuthorizationError for anything that is not a human
    session (static tokens included, whatever actor name they carry) and for
    a missing or disabled account."""
    from repositories import user_repo

    if not isinstance(actor, AuthenticatedActor) or not actor.is_human_session:
        raise AuthorizationError(NOT_HUMAN_SESSION)
    # LC-01B.1-P2-01: the session names the exact account that signed in.
    # It is found by that immutable id, never by email, so deleting an
    # account and reusing its email cannot revive the old session. A human
    # session without an id (issued before this change) is not upgraded.
    account_id = actor.account_id
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise AuthorizationError(SESSION_NOT_BOUND)
    account = user_repo.lock_current_account(conn, account_id)
    if not account or not account.get("is_active"):
        raise AuthorizationError(ACCOUNT_NOT_AUTHORIZED)
    if str(account.get("email") or "").strip().lower() != actor.actor.strip().lower():
        # Same id, different email: fail closed rather than act under a
        # name the session was not issued for.
        raise AuthorizationError(ACCOUNT_NOT_AUTHORIZED)
    return account


def authorize_current(conn, actor: AuthenticatedActor, permission: Permission) -> dict[str, Any]:
    """Call first inside a human command's transaction, before any
    operational write. Checks the session role (cheap, existing behaviour
    and messages), then the human-session origin, the current account and
    its CURRENT role. Returns the account row."""
    require_permission(actor, permission)
    account = current_account(conn, actor)
    if not role_has_permission(account.get("role"), permission):
        raise AuthorizationError(ACCOUNT_NOT_AUTHORIZED)
    return account


def authorizer(actor: AuthenticatedActor, permission: Permission):
    """`authorize_current` bound to an actor and permission, for services
    that open their own transaction: they call it with their connection as
    the first statement inside it."""
    return lambda conn: authorize_current(conn, actor, permission)
