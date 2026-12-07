"""Disposable PostgreSQL certification for the Inbox child-approval command."""
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
from unittest import mock
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from application.auth.models import AuthenticatedActor, Role
from application.exceptions import AuthorizationError, ConflictError
from application.work_items.movement_commands import approve_container_movements
from db_client import DispatchDatabaseClient, get_engine
from tests.integration.operations_inbox.harness import (
    require_scratch_database_url,
    reset_scratch_schema,
    scratch_database,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires a fresh disposable PostgreSQL database.",
)
DISPATCHER = AuthenticatedActor("movements@example.invalid", Role.DISPATCHER)
ACCOUNTING = AuthenticatedActor("accounting@example.invalid", Role.ACCOUNTING)


@pytest.fixture
def booking():
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    with scratch_database(url):
        engine = get_engine(url)
        group = f"QA-MOVEMENT-{uuid4().hex}"
        with engine.begin() as conn:
            intake = conn.execute(text("""
                insert into order_intake (source, intake_status, conversation_key)
                values ('synthetic', 'Needs Review', :group) returning id
            """), {"group": group}).scalar_one()
            conn.execute(text("""
                insert into order_intake_drafts (
                    conversation_key, created_from_intake_id, last_intake_id,
                    container_qty, dispatcher_confirmed_at, customer, booking_number, service_flow, container_size
                ) values (:group, :intake, :intake, 4, now(), 'Synthetic Shipper', :group, 'Export', '40HC')
            """), {"group": group, "intake": intake})
        yield engine, group, intake


def approve(booking, actor=DISPATCHER):
    _, group, intake = booking
    return approve_container_movements(
        actor=actor, intake_id=intake, conversation_key=group, expected_quantity=4,
    )


def state(booking):
    engine, group, intake = booking
    with engine.connect() as conn:
        return tuple(
            conn.execute(text(sql), {"group": group, "intake": intake}).scalars().all()
            for sql in (
                "select to_jsonb(l) from loads l where source_intake_id=:intake or parent_booking_key=:group order by id",
                "select to_jsonb(i) from order_intake i where id=:intake",
                "select to_jsonb(d) from order_intake_drafts d where conversation_key=:group",
                "select to_jsonb(c) from load_communications c where intake_id=:intake order by id",
                "select to_jsonb(s) from status_events s join loads l on l.id=s.load_id where l.source_intake_id=:intake order by s.id",
            )
        )


def test_concurrent_and_repeated_approval_preserve_four_stable_slots(booking):
    gate = Barrier(2)
    def concurrent_approval():
        gate.wait(timeout=10)
        return approve(booking)

    with ThreadPoolExecutor(max_workers=2) as workers:
        requests = [workers.submit(concurrent_approval) for _ in range(2)]
        first, second = (run.result(timeout=15) for run in requests)
    assert first.load_ids_by_slot == second.load_ids_by_slot
    assert sorted([len(first.created_load_ids), len(second.created_load_ids)]) == [0, 4]
    assert set(first.load_ids_by_slot) == {1, 2, 3, 4}
    assert len(set(first.load_ids_by_slot.values())) == 4
    loads, intake_rows, draft, communications, events = state(booking)
    engine, group, intake = booking
    assert len(loads) == len(events) == 4
    assert len(communications) == 1
    assert {e["created_by"] for e in events} == {DISPATCHER.actor}
    assert all(row["source_intake_id"] == intake and row["is_placeholder_container"] for row in loads)
    assert all(row["container_number"] is None and row["container_total"] == 4 for row in loads)
    assert {row["source_movement_slot"]: row["id"] for row in loads} == first.load_ids_by_slot
    assert {row["container_sequence"] for row in loads} == {1, 2, 3, 4}
    assert draft[0]["containers_created"] == 4
    assert intake_rows[0]["linked_load_id"] == draft[0]["created_load_id"] == first.load_ids_by_slot[1]

    with engine.begin() as conn:
        followup = conn.execute(text("""
            insert into order_intake (source, intake_status)
            values ('synthetic', 'Needs Review') returning id
        """)).scalar_one()
        conn.execute(text("""
            update order_intake_drafts set parsed_data='{"containers":["B","A"]}', last_intake_id=:followup,
                created_from_intake_id=:followup
            where conversation_key=:group
        """), {"group": group, "followup": followup})
        DispatchDatabaseClient().update_row_fields(
            first.load_ids_by_slot[1], {"Container Number": "QATU1234567"}, conn=conn,
        )
    before = state(booking)
    assert approve(booking).load_ids_by_slot == first.load_ids_by_slot
    assert state(booking) == before
    assert before[0][0]["container_number"] == "QATU1234567"

    for sql in (
        "update loads set source_movement_slot=8 where id=:id",
        "update loads set source_intake_id=null where id=:id",
        "update loads set container_sequence=8 where id=:id",
        "delete from order_intake where id=:intake",
    ):
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(sql), {"id": first.load_ids_by_slot[1], "intake": intake})
    with pytest.raises(ConflictError):
        DispatchDatabaseClient().add_row({"Booking Number": group}, source_intake_id=intake)
    assert state(booking) == before


@pytest.mark.parametrize("failure", ["from loads where source_intake_id", "insert into loads", "insert into status_events"])
def test_faults_leave_zero_effects_and_next_attempt_succeeds(booking, failure):
    engine, _, _ = booking
    before = state(booking)

    def interrupt(_conn, _cursor, statement, *_args):
        if failure in statement:
            raise RuntimeError("Synthetic approval interruption")

    event.listen(engine, "after_cursor_execute", interrupt)
    try:
        with pytest.raises(RuntimeError, match="Synthetic approval interruption"):
            approve(booking)
    finally:
        event.remove(engine, "after_cursor_execute", interrupt)
    assert state(booking) == before
    assert len(approve(booking).created_load_ids) == 4


def test_permission_group_ownership_and_single_load_compatibility(booking):
    engine, group, intake = booking
    before = state(booking)
    with pytest.raises(AuthorizationError):
        approve(booking, ACCOUNTING)
    assert state(booking) == before

    client = DispatchDatabaseClient()
    manual = client.add_row({"Booking Number": "QA-MANUAL"})
    with engine.begin() as conn:
        conn.execute(text("""
            update loads set parent_booking_key=:group, container_sequence=1 where id=:id
        """), {"group": group, "id": manual.id})
    legacy = state(booking)
    assert legacy[0][0]["source_intake_id"] is None
    assert legacy[0][0]["source_movement_slot"] is None
    with pytest.raises(ConflictError, match="different approval"):
        approve(booking)
    assert state(booking) == legacy

    one = client.add_row({"Booking Number": "QA-SINGLE"}, source_intake_id=intake)
    retry = client.add_row({"Booking Number": "QA-SINGLE"}, source_intake_id=intake)
    assert one.created and not retry.created and retry.id == one.id
    before = state(booking)
    with pytest.raises(ConflictError):
        approve(booking)
    assert state(booking) == before


def test_actual_inbox_button_rejects_accounting_and_approves_as_dispatcher(booking):
    from streamlit.testing.v1 import AppTest

    _, group, intake = booking
    script = """
import streamlit as st
from pages_app.operations_inbox import _render_container_movement_approval
_render_container_movement_approval(
    intake_id=st.session_state.intake_id,
    conversation_key=st.session_state.group,
    quantity=4, remaining=4, disabled=False,
)
"""
    app = AppTest.from_string(script, default_timeout=15)
    app.session_state["intake_id"] = intake
    app.session_state["group"] = group
    app.session_state["calitrans_authenticated_actor"] = ACCOUNTING
    before = state(booking)
    app.run()
    app.button[0].click().run()
    assert not app.exception
    assert "does not have permission" in app.error[0].value
    assert state(booking) == before
    app.session_state["calitrans_authenticated_actor"] = DISPATCHER
    app.button[0].click().run()
    assert not app.exception
    assert not app.error
    assert len(state(booking)[0]) == 4


@pytest.mark.parametrize(
    "draft_status, intake_status, review_status, match",
    [
        ("Cancelled", None, None, "draft was cancelled"),
        (None, "Rejected", None, "rejected or a duplicate"),
        (None, "Duplicate", None, "rejected or a duplicate"),
        (None, None, "Order Cancelled", "intake was cancelled"),
        ("Cancelled", "Rejected", "Order Cancelled", "draft was cancelled"),
    ],
)
def test_ineligible_lifecycle_state_rejects_approval_with_zero_writes(
    booking, draft_status, intake_status, review_status, match,
):
    engine, group, intake = booking
    with engine.begin() as conn:
        if draft_status is not None:
            conn.execute(
                text("update order_intake_drafts set draft_status=:v where conversation_key=:group"),
                {"v": draft_status, "group": group},
            )
        if intake_status is not None:
            conn.execute(
                text("update order_intake set intake_status=:v where id=:intake"),
                {"v": intake_status, "intake": intake},
            )
        if review_status is not None:
            conn.execute(
                text("update order_intake set review_status=:v where id=:intake"),
                {"v": review_status, "intake": intake},
            )
    before = state(booking)
    with pytest.raises(ConflictError, match=match):
        approve(booking)
    assert state(booking) == before


def test_valid_first_approval_then_exact_retry_is_idempotent(booking):
    first = approve(booking)
    assert len(first.created_load_ids) == 4
    assert set(first.load_ids_by_slot) == {1, 2, 3, 4}
    after_first = state(booking)

    retry = approve(booking)
    assert retry.load_ids_by_slot == first.load_ids_by_slot
    assert retry.created_load_ids == ()
    assert state(booking) == after_first


def test_full_pending_draft_panel_renders_without_crash_and_approves_as_dispatcher(booking):
    """Exercises the real _render_active_pending_order_draft_panel (not just
    the extracted approval button) to reproduce the reported ai_suggestion
    NameError: that dead code lived inside this panel's function body until
    it was split out into _ops_extract_ai_reply_draft."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    _, group, intake = booking
    script = """
import streamlit as st
from pages_app.operations_inbox import _render_active_pending_order_draft_panel
_render_active_pending_order_draft_panel(
    selected_id=st.session_state.intake_id,
    selected_conversation_key=st.session_state.group,
    matched_load_id=None,
    final_decision={"queue": "New Orders", "work_type": "New Booking"},
    subject="New Booking",
    sender="customer@example.invalid",
)
"""
    app = AppTest.from_string(script, default_timeout=15)
    app.session_state["intake_id"] = intake
    app.session_state["group"] = group
    app.session_state["calitrans_authenticated_actor"] = ACCOUNTING

    real_expander = st.expander

    def _force_open_expander(label, *args, **kwargs):
        container = real_expander(label, *args, **kwargs)
        container.open = True
        return container

    approve_button_key = f"create_child_container_work_orders_{intake}_{group}"

    with mock.patch.object(st, "expander", _force_open_expander):
        app.run()
        assert not app.exception
        # The real panel renders the "Save Latest Agreed Draft Details" form
        # submit button before the approval button - select by key, not
        # position, so this stays correct if the panel grows more buttons.
        approve_button = app.button(key=approve_button_key)

        approve_button.click().run()
        assert not app.exception
        assert "does not have permission" in app.error[0].value
        assert state(booking)[0] == []

        app.session_state["calitrans_authenticated_actor"] = DISPATCHER
        app.button(key=approve_button_key).click().run()
        assert not app.exception
        assert not app.error
        assert len(state(booking)[0]) == 4


def test_migration_preserves_preexisting_rows_and_rejects_wrong_index(booking):
    from pathlib import Path

    engine, _, _ = booking
    ddl = Path("database/source_movement_identity_migration.sql").read_text()
    with engine.connect() as conn:
        with conn.begin() as migration:
            conn.execute(text("create schema movement_upgrade_test"))
            conn.execute(text("set local search_path to movement_upgrade_test, public"))
            conn.execute(text("""
                create table order_intake (id integer primary key);
                create table loads (
                    id integer primary key,
                    source_intake_id bigint references order_intake(id) on delete set null,
                    parent_booking_key text, container_sequence integer, container_total integer
                );
                create unique index ux_loads_source_intake_id on loads(source_intake_id)
                    where source_intake_id is not null;
                create unique index idx_loads_parent_booking_container_sequence
                    on loads(parent_booking_key, container_sequence) where parent_booking_key is not null;
                insert into order_intake values (1);
                insert into loads values (10, 1, null, null, null), (11, null, 'legacy-group', 1, 4);
            """))
            with pytest.raises(DBAPIError, match="Unexpected intake or booking-group uniqueness"), conn.begin_nested():
                conn.execute(text("drop index ux_loads_source_intake_id"))
                conn.exec_driver_sql(ddl)
            conn.exec_driver_sql(ddl)
            rows = conn.execute(text("""
                select id, source_intake_id, parent_booking_key, container_sequence, source_movement_slot
                from loads order by id
            """)).all()
            assert rows == [(10, 1, None, None, None), (11, None, "legacy-group", 1, None)]
            migration.rollback()



def test_single_and_child_approval_race_has_one_winning_mode(booking):
    _, group, intake = booking
    gate = Barrier(2)

    def attempt(action):
        gate.wait(timeout=10)
        try:
            return action()
        except ConflictError:
            return None

    def single():
        return DispatchDatabaseClient().add_row({"Booking Number": group}, source_intake_id=intake)

    with ThreadPoolExecutor(max_workers=2) as workers:
        batch = workers.submit(attempt, lambda: approve(booking))
        individual = workers.submit(attempt, single)
        batch_result, single_result = batch.result(timeout=15), individual.result(timeout=15)

    assert (batch_result is None) != (single_result is None)
    loads = state(booking)[0]
    assert len(loads) == (4 if batch_result else 1)
    assert all((row["source_movement_slot"] is not None) == bool(batch_result) for row in loads)
