"""Shared helper for compliance commands."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

from application.auth.models import AuthenticatedActor


def resolve_app_user_id(conn: Connection, actor: AuthenticatedActor) -> int | None:
    """Best-effort actor.actor (email/dev-mode label) -> app_users.id
    lookup for verified_by/acknowledged_by audit columns. Returns None
    (not an error) when the acting identity has no app_users row - those
    columns are nullable by design (e.g. a bearer-token API actor or a
    dev-mode label is not guaranteed to have a Streamlit login account) -
    the permission check already gated who may call the command; this is
    an audit nicety, not the authorization boundary."""
    row = conn.execute(
        text("select id from app_users where lower(email) = lower(:email)"),
        {"email": actor.actor},
    ).first()
    return row[0] if row is not None else None
