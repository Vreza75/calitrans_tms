# application/dispatch/commands.py

from __future__ import annotations

"""Dispatch Board mutation commands - previously
pages_app/dispatch_board.py called DispatchDatabaseClient/
dispatch_transition_service/dispatch_data_service directly from inside
Streamlit button handlers with no authorization check. Every command
here requires Permission.DISPATCH_TRANSITION before writing.

Status transitions themselves (Save Status Update's status-change path)
are NOT handled here - application.loads.commands.transition_load is the
one canonical command wrapping dispatch_transition_service.apply_transition
(reused by both pages_app/dispatch_board.py and api/routers/loads.py as
of the Phase 5B closure pass, converging what were briefly two parallel
implementations onto one)."""

from typing import Any

from application.auth.models import AuthenticatedActor
from application.auth.current import authorize_current
from application.auth.permissions import Permission, require_permission
from application.common.versions import LOAD_CHANGED, lock_load_at_revision, require_expected, require_revision
from application.exceptions import NotFoundError, StaleVersionError
from application.dispatch.models import DispatchTransitionResult


def update_dispatch_assignment(
    *,
    actor: AuthenticatedActor,
    load_id: int,
    updates: dict[str, Any],
    expected_driver: str | None,
    expected_truck: str | None,
    expected_row_revision: Any,
) -> Any:
    """Driver/Truck/Chassis-only update with no status change (the
    operational Status tab's pre-transition assignment write).

    Mandatory contract (LC-01B.2 / M-02): `expected_driver` and
    `expected_truck` (as displayed; empty string for unassigned) and
    `expected_row_revision`. All three are checked under the row lock inside
    the write's transaction, before the no-op check (P2-04): any mismatch is
    a StaleVersionError (409) with nothing written, even when there is
    nothing to change. Returns the load's row revision after the call, so a
    caller can chain a second guarded write from it."""
    require_permission(actor, Permission.DISPATCH_TRANSITION)
    expected_revision = require_revision(expected_row_revision)
    expected_driver = require_expected(expected_driver, field="expected_driver", subject="this load's driver")
    expected_truck = require_expected(expected_truck, field="expected_truck", subject="this load's truck")

    from sqlalchemy import text

    from db_client import DispatchDatabaseClient, transaction

    with transaction() as conn:
        authorize_current(conn, actor, Permission.DISPATCH_TRANSITION)  # LC-01B.1
        current = conn.execute(
            text("select driver_name, truck_assigned, row_revision from loads where id = :id for update"),
            {"id": int(load_id)},
        ).first()
        if current is None:
            raise NotFoundError(f"Load {load_id} not found.")
        if int(current[2]) != expected_revision or \
                str(current[0] or "").strip() != expected_driver.strip() or \
                str(current[1] or "").strip() != expected_truck.strip():
            raise StaleVersionError(LOAD_CHANGED)
        if not updates:  # P2-04: only after the checks above
            return int(current[2])
        return DispatchDatabaseClient().update_row_fields(
            load_id, updates, conn=conn, created_by=actor.actor, expected_row_revision=expected_revision
        )


def apply_legacy_status_update(
    *,
    actor: AuthenticatedActor,
    load_id: int,
    updates: dict[str, Any],
    expected_row_revision: Any,
) -> Any:
    """The legacy (pre-dispatch) status tab's direct write - status,
    driver/truck/chassis, and notes all in one update_row_fields call,
    bypassing apply_transition's validate_transition() checks. This
    predates Phase 5B and is not fixed here (see docs/AUTHENTICATION.md's
    known-gaps note) - this command only adds the permission check in
    front of the existing behavior, unchanged otherwise.

    `expected_row_revision` is mandatory (M-02) and is checked inside the
    transaction before the no-op check (P2-04): stale -> StaleVersionError
    with nothing written, even when there is nothing to change. Returns the
    load's row revision after the call."""
    require_permission(actor, Permission.DISPATCH_TRANSITION)
    expected_revision = require_revision(expected_row_revision)

    from db_client import DispatchDatabaseClient, transaction

    with transaction() as conn:
        authorize_current(conn, actor, Permission.DISPATCH_TRANSITION)  # LC-01B.1
        if not updates:  # P2-04: a no-op still proves the operator's view is current
            return lock_load_at_revision(conn, load_id, expected_revision)
        return DispatchDatabaseClient().update_row_fields(
            load_id, updates, conn=conn, created_by=actor.actor, expected_row_revision=expected_revision
        )


def save_dispatch_progress(
    *,
    actor: AuthenticatedActor,
    load_id: int,
    current_location: str,
    eta_value: Any,
    live_load_status: str,
    live_unload_status: str,
    expected_row_revision: Any,
) -> Any:
    """`expected_row_revision` is mandatory (M-02): the progress write is
    guarded by it inside its transaction (stale -> StaleVersionError,
    nothing written). Returns the load's new row revision.

    LC-08-SCHEMA-01: the columns this writes (current_location, eta,
    live_load_status, live_unload_status, last_driver_update) are created by
    no repository migration, so this command is not certified against a
    database built from the repository."""
    require_permission(actor, Permission.DISPATCH_TRANSITION)
    require_revision(expected_row_revision)

    from db_client import transaction
    from services.dispatch_data_service import _update_load_extra_fields

    with transaction() as conn:
        authorize_current(conn, actor, Permission.DISPATCH_TRANSITION)  # LC-01B.1
        return _update_load_extra_fields(
            load_id, current_location, eta_value, live_load_status, live_unload_status, conn=conn,
            expected_row_revision=expected_row_revision,
        )


def mark_load_ready_for_billing(
    *, actor: AuthenticatedActor, load_id: int, expected_row_revision: Any
) -> DispatchTransitionResult:
    """The "Mark Ready for ProfitTools" action - hands a load off from
    dispatch to the billing pipeline. Requires DISPATCH_TRANSITION (a
    dispatch-side action performed by dispatch/manager/admin), not a
    billing permission - accounting does not initiate this handoff.
    `expected_row_revision` is mandatory (M-02)."""
    require_permission(actor, Permission.DISPATCH_TRANSITION)
    require_revision(expected_row_revision)

    from db_client import DispatchDatabaseClient, transaction

    with transaction() as conn:
        authorize_current(conn, actor, Permission.DISPATCH_TRANSITION)  # LC-01B.1
        DispatchDatabaseClient().update_row_fields(
            load_id, {"Status": "Ready for ProfitTools"}, conn=conn, created_by=actor.actor,
            expected_row_revision=expected_row_revision,
        )
    return DispatchTransitionResult(ok=True, reason="", status="Ready for ProfitTools", closeout_stage="")


def log_dispatch_communication(
    *,
    actor: AuthenticatedActor,
    load_id: int,
    message_type: str,
    direction: str,
    recipient: str,
    message_body: str,
    provider: str = "internal",
) -> None:
    """Covers the 5 remaining Dispatch Board note/message-logging buttons
    (Save Message, Copy/Paste Ready, Save Driver Communication, Save
    Customer Note, Save Operational Note) - all write to dispatch_messages
    via services.dispatch_data_service._insert_dispatch_message. A
    distinct permission from DRIVER_MESSAGE_SEND (Phase 5's
    mark_load_ready_to_dispatch, which actually sends an SMS through
    Twilio) - this is internal logging with no external side effect."""
    require_permission(actor, Permission.DISPATCH_COMMUNICATION_LOG)

    from db_client import transaction
    from services.dispatch_data_service import _insert_dispatch_message

    with transaction() as conn:
        authorize_current(conn, actor, Permission.DISPATCH_COMMUNICATION_LOG)  # LC-01B.1
        _insert_dispatch_message(
            load_id, message_type, direction, recipient, message_body, provider=provider, sent_by=actor.actor,
            conn=conn,
        )
