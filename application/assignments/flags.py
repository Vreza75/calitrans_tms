from __future__ import annotations

"""Phase 10D-4 feature flags (plan Sec2.14). Same pattern as
services/driver_sms_service.py::sms_enabled - config.get_secret-backed,
default off, read fresh on every call (no caching - an operator flipping
a flag must take effect without a process restart).

All four of the plan's flags live here (FEATURES_ENABLED,
ELIGIBILITY_ENFORCED, MAINTENANCE_MODE, and - as of 10D-5A -
WORKSPACE_VISIBLE, purely a Next.js nav/page-visibility concern with no
enforcement implication either way, see plan Sec2.14's own table).

All four default OFF/false - this phase ships built and QA-tested, not
production-active. No test, migration, seed, or script in this phase
ever sets any of these to true against a real deployment target."""

from config import get_secret


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def owner_operator_features_enabled() -> bool:
    """Whether the new tables/commands are live at all - enrollments/
    compliance writes already work regardless (10D-2/10D-3 have their
    own permission boundary, not gated by this flag), but this
    specifically controls whether apply_transition begins creating a
    driver_assignments row for every driver/truck write. See plan
    Sec2.14: once true with real data, not a simple toggle back off."""
    return _truthy(get_secret("OWNER_OPERATOR_FEATURES_ENABLED", "false"))


def owner_operator_eligibility_enforced() -> bool:
    """Whether the compliance hard-block actually blocks create_assignment/
    apply_transition. Requires owner_operator_features_enabled() to mean
    anything. Does NOT and cannot gate the overlap constraint (no flag
    exists for that - it is a database EXCLUDE constraint, plan Sec2.11).
    Last resort to flip off per plan Sec2.14's corrected priority order -
    not a default incident response."""
    return _truthy(get_secret("OWNER_OPERATOR_ELIGIBILITY_ENFORCED", "false"))


def owner_operator_workspace_visible() -> bool:
    """Phase 10D-5A: cosmetic only (plan Sec2.14) - whether the Next.js
    nav links to the owner-operator workspace and whether that
    workspace's own pages render their content instead of a "not yet
    enabled" placeholder. No enforcement implication either way - every
    underlying command/endpoint enforces its own permissions regardless
    of this flag's value."""
    return _truthy(get_secret("OWNER_OPERATOR_WORKSPACE_VISIBLE", "false"))


def owner_operator_maintenance_mode() -> bool:
    """Break-glass: when true, every write command in the owner-operator
    domain (enrollments, compliance, assignments) must raise a clean
    'system in maintenance' error; reads are unaffected. Independent of
    the other two flags - freezes the domain rather than reverting it."""
    return _truthy(get_secret("OWNER_OPERATOR_MAINTENANCE_MODE", "false"))


def assert_owner_operator_writable() -> None:
    from application.exceptions import CommandFailedError
    if owner_operator_maintenance_mode():
        raise CommandFailedError("The owner-operator domain is in maintenance mode.")
