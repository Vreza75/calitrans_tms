"""LC-01B.1: every human command authorizes the CURRENT account, and only
human sessions qualify.

Static guard: each public function taking an `actor` in the application
command modules must reach the shared helper where it always runs (P3-01):
authorize_current as the first statement of a `with transaction()` block,
an unconditional `authorize=authorizer(...)` argument, or an unconditional
call to a module helper that does one of these. A check inside an if/else,
loop, except handler, short-circuit or conditional expression, or after the
first statement, does not count. The services that receive the callback
must call it first in their own transaction. The behavioural tests (here
and on PostgreSQL) remain the primary evidence; this guard catches drift. The matrix is pinned at 27 commands, so the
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
from tests.version_support import REVISION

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
# Services that own their transaction and receive an authorize callback.
AUTHORIZE_CALLBACK_SERVICES = [
    ("services/dispatch_transition_service.py", "apply_transition"),
    ("services/operations_inbox_service.py", "create_load_from_inbox_item"),
    ("services/operations_inbox_service.py", "update_load_from_inbox_item"),
    ("repositories/work_item_repo.py", "update_order_draft_fields"),
]

# P3-01: an authorizing call only counts where it always runs. The guard walks
# a function's statements, descending only into `with` blocks and `try`
# bodies - never into if/elif/else, loops, except handlers, lambdas or
# conditional expressions. Inside a `with transaction()` block the check must
# be the first statement (imports aside, also inside a leading `try`), so it
# runs before anything else the transaction does.


def _name(func: ast.AST) -> str:
    return func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")


def _unconditional_calls(node: ast.AST):
    """Calls evaluated whenever the statement runs (not in a lambda, a
    conditional expression's branches, a short-circuited operand or a
    comprehension)."""
    if isinstance(node, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef, ast.ListComp, ast.SetComp,
                         ast.DictComp, ast.GeneratorExp)):
        return
    if isinstance(node, ast.IfExp):
        yield from _unconditional_calls(node.test)
        return
    if isinstance(node, ast.BoolOp):
        yield from _unconditional_calls(node.values[0])
        return
    if isinstance(node, ast.Call):
        yield node
    for child in ast.iter_child_nodes(node):
        yield from _unconditional_calls(child)


def _straight_line(body):
    """Statements that run whenever `body` runs, in order, with `with` and
    `try` bodies flattened in; conditional and looping constructs are not
    entered, and nothing after a `return` or `raise` is reached."""
    def walk(stmts):
        for stmt in stmts:
            yield stmt
            if isinstance(stmt, (ast.Return, ast.Raise)):
                return True
            if isinstance(stmt, (ast.With, ast.AsyncWith, ast.Try)):
                stopped = yield from walk(stmt.body)
                if stopped:
                    return True
        return False

    yield from walk(body)


def _transactions_outside_straight_line(stmt) -> bool:
    """Whether `stmt` may open a transaction in a part the straight-line walk
    does not enter (an if/else, loop or except branch, a nested block), so it
    could run - and write - before a later check."""
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        parts = [item.context_expr for item in stmt.items]
    elif isinstance(stmt, ast.Try):
        parts = stmt.handlers + stmt.orelse + stmt.finalbody
    elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return False
    else:
        parts = [stmt]
    return any(_is_transaction(n) for part in parts for n in ast.walk(part))


def _is_transaction(stmt: ast.AST) -> bool:
    return isinstance(stmt, ast.With) and any(
        isinstance(item.context_expr, ast.Call) and _name(item.context_expr.func) == "transaction"
        for item in stmt.items)


def _first_effective(body):
    for stmt in body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(stmt, ast.Try):
            return _first_effective(stmt.body)
        return stmt
    return None


def _statement_calls(stmt) -> list[ast.Call]:
    if isinstance(stmt, (ast.Expr, ast.Assign, ast.AnnAssign, ast.Return)) and stmt.value is not None:
        return list(_unconditional_calls(stmt.value))
    return []


def _tx_starts_with(tx: ast.With, accept) -> bool:
    first = _first_effective(tx.body)
    return first is not None and accept(first)


def _starts_with_authorize_current(stmt) -> bool:
    return any(_name(c.func) == "authorize_current" for c in _statement_calls(stmt))


def _starts_with_authorize_callback(stmt) -> bool:
    """`if authorize is not None: authorize(conn)` - the callback form."""
    return (isinstance(stmt, ast.If) and not stmt.orelse and isinstance(stmt.test, ast.Compare)
            and isinstance(stmt.test.left, ast.Name) and stmt.test.left.id == "authorize"
            and isinstance(stmt.test.ops[0], ast.IsNot) and len(stmt.body) == 1
            and any(_name(c.func) == "authorize" for c in _statement_calls(stmt.body[0])))


def _functions(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    return {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}


def _authorizes(fn: ast.FunctionDef, functions: dict, seen=frozenset()) -> bool:
    """True when the shared check always runs before the function's first
    transaction: walking straight-line code in order, an authorizing point
    is reached before any unauthorized `with transaction()` - including one
    nested in a branch, loop or handler of an earlier statement - and before
    any `return` or `raise`. When that point is an authorized transaction,
    every later transaction must start with the check too (a pre-check does
    not cover a later write transaction)."""
    if fn.name in seen:
        return False
    seen = seen | {fn.name}
    statements = list(_straight_line(fn.body))
    for index, stmt in enumerate(statements):
        if _is_transaction(stmt):
            if not _tx_starts_with(stmt, _starts_with_authorize_current):
                return False
            return all(
                (_tx_starts_with(later, _starts_with_authorize_current) if _is_transaction(later)
                 else not _transactions_outside_straight_line(later))
                for later in statements[index + 1:])
        if isinstance(stmt, ast.FunctionDef):
            if _authorizes(stmt, functions, seen):
                return True  # a nested executor (admin._authorized_executor)
            continue
        for call in _statement_calls(stmt) + [c for w in ([stmt] if isinstance(stmt, ast.With) else [])
                                               for item in w.items for c in _unconditional_calls(item.context_expr)]:
            if any(k.arg == "authorize" and isinstance(k.value, ast.Call) and _name(k.value.func) == "authorizer"
                   for k in call.keywords):
                return True
            helper = functions.get(_name(call.func))
            if helper is not None and _name(call.func).startswith("_") and _authorizes(helper, functions, seen):
                return True
        if _transactions_outside_straight_line(stmt):
            return False
    return False


def _callback_service_authorizes_first(fn: ast.FunctionDef) -> bool:
    """The callback runs first in the service's first straight-line
    transaction."""
    for stmt in _straight_line(fn.body):
        if _is_transaction(stmt):
            return _tx_starts_with(stmt, _starts_with_authorize_callback)
    return False


def human_commands():
    found = []
    for rel in COMMAND_MODULES:
        tree = ast.parse((ROOT / rel).read_text())
        functions = _functions(tree)
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
                continue
            params = {a.arg for a in node.args.args + node.args.kwonlyargs}
            if "actor" not in params or (rel, node.name) in READ_PROJECTIONS:
                continue
            found.append((rel, node.name, _authorizes(node, functions)))
    return found


def test_command_matrix_is_exactly_27_human_commands():
    assert len(human_commands()) == 27, [f"{r}::{n}" for r, n, _ in human_commands()]


@pytest.mark.parametrize("rel, name, authorizes", human_commands(), ids=lambda v: v if isinstance(v, str) else "")
def test_every_human_command_authorizes_the_current_account(rel, name, authorizes):
    assert authorizes, f"{rel}::{name} must call authorize_current/authorizer inside its transaction"


def test_read_projection_uses_the_shared_current_account_helper():
    tree = ast.parse((ROOT / "application/work_items/customer_confirmation.py").read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "get_customer_confirmation_state")
    assert any(_is_transaction(stmt) and _tx_starts_with(
        stmt, lambda first: any(_name(c.func) == "current_account" for c in _statement_calls(first)))
        for stmt in _straight_line(fn.body))
    assert "lock_current_account" not in ast.unparse(fn)  # no private copy of the check


@pytest.mark.parametrize("rel, name", AUTHORIZE_CALLBACK_SERVICES)
def test_callback_services_run_the_check_first_in_their_transaction(rel, name):
    fn = _functions(ast.parse((ROOT / rel).read_text()))[name]
    assert _callback_service_authorizes_first(fn), f"{rel}::{name} must call authorize(conn) first in its transaction"


# P3-01: the guard itself refuses checks that do not always run first.
_GUARD_CASES = {
    "first_in_transaction": (True, """
def cmd(*, actor):
    with transaction() as conn:
        from x import y
        authorize_current(conn, actor, P)
        write(conn)
"""),
    "first_inside_leading_try": (True, """
def cmd(*, actor):
    with transaction() as conn:
        try:
            authorize_current(conn, actor, P)
            write(conn)
        except BaseException:
            cleanup()
            raise
"""),
    "callback_keyword": (True, """
def cmd(*, actor):
    try:
        return service(1, authorize=authorizer(actor, P))
    except ConflictError:
        raise
"""),
    "delegated_helper": (True, """
def _helper(actor):
    with transaction() as conn:
        authorize_current(conn, actor, P)
def cmd(*, actor):
    _helper(actor)
"""),
    "unreachable_if_false": (False, """
def cmd(*, actor):
    with transaction() as conn:
        if False:
            authorize_current(conn, actor, P)
        write(conn)
"""),
    "conditional_branch": (False, """
def cmd(*, actor):
    with transaction() as conn:
        if actor.role == "admin":
            authorize_current(conn, actor, P)
        write(conn)
"""),
    "else_branch": (False, """
def cmd(*, actor):
    with transaction() as conn:
        if flag:
            pass
        else:
            authorize_current(conn, actor, P)
        write(conn)
"""),
    "after_the_write": (False, """
def cmd(*, actor):
    with transaction() as conn:
        write(conn)
        authorize_current(conn, actor, P)
"""),
    "outside_any_transaction": (False, """
def cmd(*, actor):
    authorize_current(None, actor, P)
    with transaction() as conn:
        write(conn)
"""),
    "in_a_loop": (False, """
def cmd(*, actor):
    for _ in []:
        with transaction() as conn:
            authorize_current(conn, actor, P)
"""),
    "in_an_except_handler": (False, """
def cmd(*, actor):
    with transaction() as conn:
        try:
            write(conn)
        except Exception:
            authorize_current(conn, actor, P)
"""),
    "short_circuited": (False, """
def cmd(*, actor):
    with transaction() as conn:
        flag and authorize_current(conn, actor, P)
        write(conn)
"""),
    "conditional_expression": (False, """
def cmd(*, actor):
    with transaction() as conn:
        authorize_current(conn, actor, P) if flag else None
        write(conn)
"""),
    "callback_keyword_in_if": (False, """
def cmd(*, actor):
    if flag:
        return service(1, authorize=authorizer(actor, P))
    return service(1)
"""),
    "dead_code_after_return": (False, """
def cmd(*, actor):
    with transaction() as conn:
        write(conn)
    return
    with transaction() as conn:
        authorize_current(conn, actor, P)
"""),
    "after_a_raise": (False, """
def cmd(*, actor):
    write_outside()
    raise SystemExit
    with transaction() as conn:
        authorize_current(conn, actor, P)
"""),
    "early_return_branch_writes_first": (False, """
def cmd(*, actor):
    if flag:
        with transaction() as conn:
            write(conn)
        return
    with transaction() as conn:
        authorize_current(conn, actor, P)
"""),
    "write_transaction_then_authorized_transaction": (False, """
def cmd(*, actor):
    with transaction() as conn:
        write(conn)
    with transaction() as conn:
        authorize_current(conn, actor, P)
"""),
    "write_transaction_then_authorizing_helper": (False, """
def _helper(actor):
    with transaction() as conn:
        authorize_current(conn, actor, P)
def cmd(*, actor):
    with transaction() as conn:
        write(conn)
    _helper(actor)
"""),
    "try_raises_then_write_in_handler": (False, """
def cmd(*, actor):
    try:
        raise ValueError
        with transaction() as conn:
            authorize_current(conn, actor, P)
    except ValueError:
        with transaction() as conn:
            write(conn)
"""),
    "precheck_then_authorized_write": (True, """
def cmd(*, actor):
    with transaction() as conn:
        authorize_current(conn, actor, P)
    stage()
    committing = False
    try:
        with transaction() as conn:
            authorize_current(conn, actor, P)
            write(conn)
            committing = True
    except BaseException:
        if not committing:
            discard()
        raise
"""),
    "precheck_then_unauthorized_write": (False, """
def cmd(*, actor):
    with transaction() as conn:
        authorize_current(conn, actor, P)
    stage()
    with transaction() as conn:
        write(conn)
"""),
    "precheck_then_write_in_a_later_branch": (False, """
def cmd(*, actor):
    with transaction() as conn:
        authorize_current(conn, actor, P)
    if flag:
        with transaction() as conn:
            write(conn)
"""),
    "helper_called_conditionally": (False, """
def _helper(actor):
    with transaction() as conn:
        authorize_current(conn, actor, P)
def cmd(*, actor):
    if flag:
        _helper(actor)
"""),
}


@pytest.mark.parametrize("case", sorted(_GUARD_CASES))
def test_guard_accepts_only_checks_that_always_run_first(case):
    expected, source = _GUARD_CASES[case]
    functions = _functions(ast.parse(source))
    assert _authorizes(functions["cmd"], functions) is expected


@pytest.mark.parametrize("case, expected", [
    ("if authorize is not None:\n        authorize(conn)\n    write(conn)", True),
    ("write(conn)\n    if authorize is not None:\n        authorize(conn)", False),
    ("if False:\n        authorize(conn)\n    write(conn)", False),
    ("return\n    if authorize is not None:\n        authorize(conn)", False),
    ("if authorize is not None:\n        pass\n    else:\n        authorize(conn)", False),
])
def test_callback_guard_accepts_only_the_first_statement_form(case, expected):
    source = f"def svc(authorize=None):\n  with transaction() as conn:\n    {case}\n"
    assert _callback_service_authorizes_first(_functions(ast.parse(source))["svc"]) is expected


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
            commands.update_load_from_work_item(1, 2, {"Customer": "C"}, actor=actor, expected_row_revision=REVISION,
                                                expected_load_row_revision=REVISION)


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
