"""LC-01B.1: every human command authorizes the CURRENT account, and only
human sessions qualify.

Static guard: each public function taking an `actor` in the application
command modules must call authorize_current / authorizer (or, for the one
read projection, current_account). A new human command that skips the
shared helper fails this test. The matrix is pinned at 27 commands, so the
canonical architecture document stays accurate.

Unit checks of application.auth.current use synthetic accounts (no DB).
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from application.auth.current import authorize_current, current_account, role_has_permission
from application.auth.models import ORIGIN_HUMAN_SESSION, ORIGIN_STATIC_TOKEN, AuthenticatedActor, Role
from application.auth.permissions import Permission
from application.exceptions import AuthorizationError
from tests.auth_support import human_actor

ROOT = Path(__file__).resolve().parents[1]
COMMAND_MODULES = [
    "application/loads/commands.py",
    "application/dispatch/commands.py",
    "application/documents/commands.py",
    "application/admin/commands.py",
    "application/port_houston/commands.py",
    "application/inbox/commands.py",
    "application/order_drafts/commands.py",
    "application/work_items/commands.py",
    "application/work_items/movement_commands.py",
    "application/work_items/customer_confirmation.py",
]
READ_PROJECTIONS = {("application/work_items/customer_confirmation.py", "get_customer_confirmation_state")}
AUTHORIZING_CALLS = {"authorize_current", "authorizer", "_authorized_executor"}


def _calls(node: ast.AST) -> set[str]:
    names = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            func = sub.func
            names.add(func.id if isinstance(func, ast.Name) else getattr(func, "attr", ""))
    return names


def _helper_authorizes(tree: ast.Module, name: str) -> bool:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return bool(_calls(node) & AUTHORIZING_CALLS)
    return False


def human_commands():
    found = []
    for rel in COMMAND_MODULES:
        tree = ast.parse((ROOT / rel).read_text())
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
                continue
            params = {a.arg for a in node.args.args + node.args.kwonlyargs}
            if "actor" not in params or (rel, node.name) in READ_PROJECTIONS:
                continue
            calls = _calls(node)
            # A command may delegate to a private helper in its module that
            # authorizes (e.g. _update_load_fields_with_event).
            delegated = any(_helper_authorizes(tree, c) for c in calls if c.startswith("_"))
            found.append((rel, node.name, bool(calls & AUTHORIZING_CALLS) or delegated))
    return found


def test_command_matrix_is_exactly_27_human_commands():
    assert len(human_commands()) == 27, [f"{r}::{n}" for r, n, _ in human_commands()]


@pytest.mark.parametrize("rel, name, authorizes", human_commands(), ids=lambda v: v if isinstance(v, str) else "")
def test_every_human_command_authorizes_the_current_account(rel, name, authorizes):
    assert authorizes, f"{rel}::{name} must call authorize_current/authorizer inside its transaction"


def test_read_projection_uses_the_shared_current_account_helper():
    tree = ast.parse((ROOT / "application/work_items/customer_confirmation.py").read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "get_customer_confirmation_state")
    assert "current_account" in _calls(fn)
    assert "lock_current_account" not in _calls(fn)  # no private copy of the check


def test_no_command_module_reads_the_account_table_itself():
    for rel in COMMAND_MODULES:
        assert "lock_current_account" not in (ROOT / rel).read_text(), rel


# --- application.auth.current --------------------------------------------------

def test_active_account_with_current_permission_is_authorized(accounts):
    actor = accounts.human("d@example.test", Role.DISPATCHER)
    assert authorize_current(object(), actor, Permission.LOAD_EDIT)["email"] == "d@example.test"


@pytest.mark.parametrize("setup", ["missing", "disabled", "demoted"])
def test_non_current_accounts_are_refused(accounts, setup):
    actor = human_actor("d@example.test", Role.DISPATCHER)
    if setup == "disabled":
        accounts.add(actor.actor, Role.DISPATCHER, active=False)
    elif setup == "demoted":
        accounts.add(actor.actor, Role.ACCOUNTING)
    with pytest.raises(AuthorizationError):
        authorize_current(object(), actor, Permission.LOAD_EDIT)


def test_static_token_matching_an_active_account_is_refused_before_any_lookup(accounts):
    accounts.add("d@example.test", Role.ADMIN)
    static = AuthenticatedActor("d@example.test", Role.ADMIN, origin=ORIGIN_STATIC_TOKEN)
    with pytest.raises(AuthorizationError):
        authorize_current(object(), static, Permission.LOAD_EDIT)
    with pytest.raises(AuthorizationError):
        current_account(object(), static)
    assert accounts.lookups == []


@pytest.mark.parametrize("actor", [
    AuthenticatedActor("system:inbox-worker", Role.ADMIN),
    AuthenticatedActor("system:inbox-scheduler", Role.ADMIN),
    AuthenticatedActor("d@example.test", Role.ADMIN, origin="anything-else"),
])
def test_service_and_unspecified_origins_are_refused(accounts, actor):
    accounts.add(actor.actor, Role.ADMIN)
    with pytest.raises(AuthorizationError):
        authorize_current(object(), actor, Permission.LOAD_EDIT)
    assert accounts.lookups == []


def test_session_role_is_checked_before_the_account_is_read(accounts):
    actor = accounts.human("a@example.test", Role.ACCOUNTING, current_role=Role.ADMIN)
    with pytest.raises(AuthorizationError):
        authorize_current(object(), actor, Permission.LOAD_EDIT)
    assert accounts.lookups == []  # promoted account still needs a fresh session


def test_role_has_permission_rejects_unknown_roles():
    assert role_has_permission("dispatcher", Permission.LOAD_EDIT)
    assert role_has_permission(Role.MANAGER, Permission.MASTER_DATA_EDIT)
    assert not role_has_permission("driver", Permission.LOAD_EDIT)
    assert not role_has_permission(None, Permission.LOAD_EDIT)


def test_only_signed_sessions_carry_the_human_origin(monkeypatch):
    import json

    from api.auth import _resolve_actor_from_token
    from application.auth.session_tokens import issue_session_token

    monkeypatch.setenv("SESSION_SECRET_KEY", "lc01b1-unit-secret")
    monkeypatch.setenv("API_AUTH_TOKENS", json.dumps([{"token": "s", "actor": "d@example.test", "role": "admin"}]))
    assert _resolve_actor_from_token("s").origin == ORIGIN_STATIC_TOKEN
    session = issue_session_token(human_actor("d@example.test", Role.ADMIN))
    assert _resolve_actor_from_token(session).origin == ORIGIN_HUMAN_SESSION


@pytest.mark.parametrize("command", ["create", "update"])
def test_work_item_load_commands_keep_authorization_refusals_as_403(accounts, monkeypatch, command):
    """Found by the LC-01B.1 PostgreSQL matrix: these commands wrap service
    failures in CommandFailedError, which turned an in-transaction account
    refusal into a generic failure. A refusal must stay AuthorizationError."""
    import services.operations_inbox_service as service
    from application.loads import commands

    def refuse(*args, authorize=None, **kwargs):
        authorize(object())

    monkeypatch.setattr(service, f"{command}_load_from_inbox_item", refuse)
    actor = human_actor("gone@example.test", Role.DISPATCHER)  # no current account
    with pytest.raises(AuthorizationError):
        if command == "create":
            commands.create_load_from_work_item(1, {"Booking Number": "B"}, actor=actor)
        else:
            commands.update_load_from_work_item(1, 2, {"Customer": "C"}, actor=actor)


# --- LC-01B.1-P2-01: the account is found by immutable id, never by email ------

def test_human_session_without_account_id_is_refused(accounts):
    accounts.add("d@example.test", Role.DISPATCHER)
    legacy = AuthenticatedActor("d@example.test", Role.DISPATCHER, origin=ORIGIN_HUMAN_SESSION)
    with pytest.raises(AuthorizationError):
        authorize_current(object(), legacy, Permission.LOAD_EDIT)
    assert accounts.lookups == []


def test_reused_email_on_a_new_account_does_not_authorize_the_old_session(accounts):
    old = human_actor("d@example.test", Role.DISPATCHER, account_id=101)
    accounts.add("d@example.test", Role.DISPATCHER, account_id=101)
    accounts.remove(101)
    accounts.add("d@example.test", Role.ADMIN, account_id=202)  # same email, higher role
    with pytest.raises(AuthorizationError):
        authorize_current(object(), old, Permission.LOAD_EDIT)
    assert accounts.lookups == [101]
    new = human_actor("d@example.test", Role.ADMIN, account_id=202)
    assert authorize_current(object(), new, Permission.LOAD_EDIT)["id"] == 202


def test_account_whose_email_no_longer_matches_the_session_is_refused(accounts):
    accounts.add("renamed@example.test", Role.DISPATCHER, account_id=303)
    with pytest.raises(AuthorizationError):
        authorize_current(object(), human_actor("d@example.test", Role.DISPATCHER, account_id=303),
                          Permission.LOAD_EDIT)
