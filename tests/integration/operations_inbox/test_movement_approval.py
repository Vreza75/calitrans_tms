"""Disposable PostgreSQL certification for the Inbox child-approval command."""
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
from unittest import mock
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from application.auth.models import Role
from tests.version_support import current_load_revision, current_work_item_revision
from tests.auth_support import human_actor
from application.exceptions import AuthorizationError, ConflictError
from application.work_items.movement_commands import approve_container_movements
from db_client import DispatchDatabaseClient, get_engine
from tests.integration.operations_inbox.harness import (
    ensure_app_user,
    require_scratch_database_url,
    reset_scratch_schema,
    scratch_database,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason="Requires a fresh disposable PostgreSQL database.",
)
DISPATCHER = human_actor("movements@example.invalid", Role.DISPATCHER)
ACCOUNTING = human_actor("accounting@example.invalid", Role.ACCOUNTING)


@pytest.fixture
def booking():
    url = require_scratch_database_url()
    reset_scratch_schema(url)
    with scratch_database(url):
        engine = get_engine(url)
        ensure_app_user(engine, DISPATCHER.actor, "dispatcher")  # LC-01B.1: current accounts
        ensure_app_user(engine, ACCOUNTING.actor, "accounting")
        group = f"QA-MOVEMENT-{uuid4().hex}"
        with engine.begin() as conn:
            intake = conn.execute(text("""
                insert into order_intake (source, intake_status, conversation_key, request_type)
                values ('synthetic', 'Needs Review', :group, 'New Booking') returning id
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
        ("Cancelled", None, None, "draft status 'Cancelled'"),
        (None, "Rejected", None, "intake status 'Rejected'"),
        (None, "Duplicate", None, "intake status 'Duplicate'"),
        (None, None, "Order Cancelled", "review status 'Order Cancelled'"),
        ("Cancelled", "Rejected", "Order Cancelled", "draft status 'Cancelled'"),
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


# --- PR #28 P2 remediation: explicit first-approval eligibility and exact retry ---

_SNAPSHOT_TABLES = (
    "loads", "status_events", "load_communications", "documents", "order_intake", "order_intake_drafts",
)


def snapshot(booking):
    """Whole-table persisted snapshot: every load, creation audit, communication,
    document, intake association and draft-progress row in the run-owned database."""
    engine, _, _ = booking
    with engine.connect() as conn:
        return {
            table: conn.execute(text(f"select to_jsonb(t) from {table} t order by t.id")).scalars().all()
            for table in _SNAPSHOT_TABLES
        }


def _set(booking, table, column, value):
    engine, group, intake = booking
    where = "conversation_key=:group" if table == "order_intake_drafts" else "id=:intake"
    with engine.begin() as conn:
        conn.execute(text(f"update {table} set {column}=:v where {where}"), {"v": value, "group": group, "intake": intake})


def _assert_rejected_with_zero_writes(booking, match, quantity=4):
    _, group, intake = booking
    before = snapshot(booking)
    with pytest.raises(ConflictError, match=match):
        approve_container_movements(
            actor=DISPATCHER, intake_id=intake, conversation_key=group, expected_quantity=quantity,
        )
    assert snapshot(booking) == before


def test_closed_work_item_via_canonical_close_command_cannot_be_approved(booking):
    from application.work_items.commands import close_work_item

    engine, _, intake = booking
    close_work_item(intake, actor=DISPATCHER, reason="No action required.",
                    expected_row_revision=current_work_item_revision(engine, intake))
    _assert_rejected_with_zero_writes(booking, "review status 'Closed'")


@pytest.mark.parametrize(
    "table, column, value, match",
    [
        # Archived and historical work.
        ("order_intake", "review_status", "Archived", "review status 'Archived'"),
        ("order_intake", "review_status", "Historical", "review status 'Historical'"),
        # Attached and exported work.
        ("order_intake", "review_status", "Attached", "review status 'Attached'"),
        ("order_intake", "review_status", "Exported", "review status 'Exported'"),
        # Quote and order already created.
        ("order_intake", "review_status", "Quote Created", "review status 'Quote Created'"),
        ("order_intake", "review_status", "Order Created", "review status 'Order Created'"),
        # Cancelled, rejected and duplicate work.
        ("order_intake", "review_status", "Order Cancelled", "review status 'Order Cancelled'"),
        ("order_intake", "intake_status", "Rejected", "intake status 'Rejected'"),
        ("order_intake", "intake_status", "Duplicate", "intake status 'Duplicate'"),
        # Created Load intake status.
        ("order_intake", "intake_status", "Created Load", "intake status 'Created Load'"),
        # Completed draft states.
        ("order_intake_drafts", "draft_status", "Created", "draft status 'Created'"),
        ("order_intake_drafts", "draft_status", "Container Work Orders Created",
         "draft status 'Container Work Orders Created'"),
        ("order_intake_drafts", "draft_status", "Cancelled", "draft status 'Cancelled'"),
        ("order_intake_drafts", "request_stage", "Order Created", "draft stage 'Order Created'"),
        ("order_intake_drafts", "request_stage", "Container Work Orders Created",
         "draft stage 'Container Work Orders Created'"),
        # Outbound sent copy persisted by the sync path ('Synced' + 'Closed').
        ("order_intake", "review_status", "Closed", "review status 'Closed'"),
        # Unknown lifecycle states fail closed.
        ("order_intake", "review_status", "Escalated Elsewhere", "review status 'Escalated Elsewhere'"),
        ("order_intake", "review_status", "", "review status ''"),
        ("order_intake", "intake_status", "Imported Legacy", "intake status 'Imported Legacy'"),
        ("order_intake_drafts", "draft_status", "Superseded", "draft status 'Superseded'"),
        ("order_intake_drafts", "request_stage", "Unrecognised Stage", "draft stage 'Unrecognised Stage'"),
    ],
)
def test_ineligible_or_unknown_lifecycle_rejects_first_approval_with_zero_writes(
    booking, table, column, value, match,
):
    _set(booking, table, column, value)
    _assert_rejected_with_zero_writes(booking, match)


def test_existing_manual_load_attachment_via_canonical_link_command_is_preserved(booking):
    from application.work_items.commands import link_work_item_to_load

    engine, _, intake = booking
    manual = DispatchDatabaseClient().add_row({"Booking Number": "QA-MANUAL-ATTACH"})
    link_work_item_to_load(intake, manual.id, actor=DISPATCHER,
                           expected_row_revision=current_work_item_revision(engine, intake),
                           expected_load_row_revision=current_load_revision(engine, manual.id))
    # Re-open the review status so only the load association blocks approval.
    _set(booking, "order_intake", "review_status", "Open")
    _assert_rejected_with_zero_writes(booking, "already linked to load")
    with engine.connect() as conn:
        assert conn.execute(text("select matched_load_id from order_intake where id=:i"), {"i": intake}).scalar_one() == manual.id


@pytest.mark.parametrize("pointer", [
    "intake_linked", "intake_matched", "intake_both_mismatched", "draft_created_load", "draft_containers_created",
    "intake_communication",
])
def test_existing_mismatched_load_pointers_reject_first_approval_and_are_not_overwritten(booking, pointer):
    engine, group, intake = booking
    client = DispatchDatabaseClient()
    one = client.add_row({"Booking Number": "QA-OTHER-1"}).id
    two = client.add_row({"Booking Number": "QA-OTHER-2"}).id
    match = "already linked to load"
    with engine.begin() as conn:
        if pointer == "intake_linked":
            conn.execute(text("update order_intake set linked_load_id=:a where id=:i"), {"a": one, "i": intake})
        elif pointer == "intake_matched":
            conn.execute(text("update order_intake set matched_load_id=:a where id=:i"), {"a": one, "i": intake})
        elif pointer == "intake_both_mismatched":
            conn.execute(text("update order_intake set linked_load_id=:a, matched_load_id=:b where id=:i"),
                         {"a": one, "b": two, "i": intake})
        elif pointer == "draft_created_load":
            conn.execute(text("update order_intake_drafts set created_load_id=:a where conversation_key=:g"),
                         {"a": one, "g": group})
            match = "already references created load"
        elif pointer == "draft_containers_created":
            conn.execute(text("update order_intake_drafts set containers_created=2 where conversation_key=:g"),
                         {"g": group})
            match = "already references created load"
        else:
            conn.execute(text("""
                insert into load_communications (load_id, intake_id, conversation_key, communication_type, direction)
                values (:a, :i, :g, 'Booking Update', 'inbound')
            """), {"a": one, "i": intake, "g": group})
            match = "already has load communications"
    _assert_rejected_with_zero_writes(booking, match)


@pytest.mark.parametrize("draft_status, intake_status, review_status", [
    ("Awaiting Document Parse", "Needs Review", "Open"),
    ("Ready for Order Review", "Ready to Create Load", "Open"),
    ("Needs Details", "Needs Customer Info", "Waiting on Customer"),
    ("Pending Review", "Needs Appointment", "Open"),
    ("Waiting Customer", "Needs Review", "Waiting on Customer"),
    ("Ready To Create", "Needs Review", "Open"),
    ("Pending Review", "Synced", "Open"),
])
def test_valid_pending_first_approval_creates_children_and_links_representative(
    booking, draft_status, intake_status, review_status,
):
    engine, group, intake = booking
    with engine.begin() as conn:
        conn.execute(text("update order_intake_drafts set draft_status=:d, request_stage='Dispatcher Confirmed Draft' "
                          "where conversation_key=:g"), {"d": draft_status, "g": group})
        conn.execute(text("update order_intake set intake_status=:s, review_status=:r where id=:i"),
                     {"s": intake_status, "r": review_status, "i": intake})
    before = snapshot(booking)
    result = approve(booking)
    after = snapshot(booking)

    assert set(result.load_ids_by_slot) == {1, 2, 3, 4}
    assert sorted(result.created_load_ids) == sorted(result.load_ids_by_slot.values())
    assert len(after["loads"]) == len(before["loads"]) + 4
    assert len(after["status_events"]) == len(before["status_events"]) + 4
    assert len(after["load_communications"]) == len(before["load_communications"]) + 1
    intake_row = next(r for r in after["order_intake"] if r["id"] == intake)
    draft_row = next(r for r in after["order_intake_drafts"] if r["conversation_key"] == group)
    first = result.load_ids_by_slot[1]
    assert intake_row["linked_load_id"] == intake_row["matched_load_id"] == first
    assert (intake_row["intake_status"], intake_row["review_status"]) == ("Created Load", "Order Created")
    assert draft_row["created_load_id"] == first and draft_row["containers_created"] == 4
    assert draft_row["draft_status"] == "Container Work Orders Created"


def _approved(booking):
    first = approve(booking)
    assert len(first.created_load_ids) == 4
    return first


def test_exact_retry_returns_existing_ids_with_zero_writes(booking):
    first = _approved(booking)
    before = snapshot(booking)
    retry = approve(booking)
    assert retry.load_ids_by_slot == first.load_ids_by_slot
    assert retry.created_load_ids == ()
    assert snapshot(booking) == before


@pytest.mark.parametrize("tamper, match", [
    ("update order_intake set linked_load_id=:other where id=:intake", "committed approval"),
    ("update order_intake set matched_load_id=:other where id=:intake", "committed approval"),
    ("update order_intake set linked_load_id=null where id=:intake", "committed approval"),
    ("update order_intake set intake_status='Needs Review' where id=:intake", "committed approval"),
    ("update order_intake set review_status='Closed' where id=:intake", "committed approval"),
    ("update order_intake set conversation_key='QA-OTHER-GROUP' where id=:intake", "committed approval"),
    ("update order_intake_drafts set created_load_id=:other where conversation_key=:group", "committed approval"),
    ("update order_intake_drafts set containers_created=3 where conversation_key=:group", "committed approval"),
    ("update order_intake_drafts set draft_status='Ready To Create' where conversation_key=:group",
     "committed approval"),
    ("update order_intake_drafts set container_qty=3 where conversation_key=:group", "movement quantity"),
    ("update order_intake_drafts set dispatcher_confirmed_at=null where conversation_key=:group",
     "movement quantity"),
    ("delete from loads where id=:slot4", "Incomplete"),
    ("""insert into loads (booking_number, parent_booking_key, container_sequence, container_total)
        values ('QA-FOREIGN', :group, 9, 4)""", "different approval"),
])
def test_retry_with_conflicting_or_incomplete_mapping_is_rejected_with_zero_writes(booking, tamper, match):
    engine, group, intake = booking
    first = _approved(booking)
    other = DispatchDatabaseClient().add_row({"Booking Number": "QA-OTHER"}).id
    with engine.begin() as conn:
        if "delete from loads" in tamper:
            conn.execute(text("delete from status_events where load_id=:slot4"), {"slot4": first.load_ids_by_slot[4]})
        conn.execute(text(tamper), {
            "other": other, "intake": intake, "group": group, "slot4": first.load_ids_by_slot[4],
        })
    _assert_rejected_with_zero_writes(booking, match)


def test_retry_with_different_expected_quantity_is_rejected_with_zero_writes(booking):
    _approved(booking)
    _assert_rejected_with_zero_writes(booking, "movement quantity", quantity=3)


# --- PR #28 P2 remediation: authoritative request-type eligibility ---

def _classify(intake_id, request_type, group, matched_load_id=None):
    """Drive the real classification writer used by the Inbox page."""
    from services.operations_inbox_service import update_intake_classification

    update_intake_classification(intake_id, request_type, group, matched_load_id, 90)


def _second_intake(booking, request_type):
    engine, group, _ = booking
    with engine.begin() as conn:
        return conn.execute(text("""
            insert into order_intake (source, intake_status, conversation_key, request_type)
            values ('synthetic', 'Synced', :group, :type) returning id
        """), {"group": group, "type": request_type}).scalar_one()


@pytest.mark.parametrize("request_type", [
    "Quote Request", "Cancellation", "Booking Update", "Billing", "POD Request",
])
def test_demonstrated_ineligible_request_types_reject_first_approval_with_zero_writes(booking, request_type):
    _, group, intake = booking
    _classify(intake, request_type, group)
    _assert_rejected_with_zero_writes(booking, f"request type '{request_type}'")


@pytest.mark.parametrize("request_type", [
    "Appointment Update", "Missing Information", "Business Communication", "Driver Issue", "Port Issue",
    "Customer Request", "No Action / FYI", "Spam/Marketing", "Other",
    # Recognised by UI routing or display but never persisted by any writer.
    "Pending Order Draft", "Pending Order Ready", "Needs Classification",
    # Not a persisted spelling of New Booking.
    "new booking", "NEW BOOKING", "New Booking Request", "",
])
def test_unsupported_request_type_evidence_rejects_first_approval_with_zero_writes(booking, request_type):
    _, group, intake = booking
    _classify(intake, request_type, group)
    _assert_rejected_with_zero_writes(booking, f"request type '{request_type}'")


def test_unclassified_schema_default_request_type_rejects_first_approval_with_zero_writes(booking):
    """request_type is NOT NULL; an unclassified intake carries the schema
    default 'Needs Classification' and must not approve."""
    engine, _, intake = booking
    with engine.begin() as conn:
        conn.execute(text("update order_intake set request_type = default where id=:i"), {"i": intake})
    _assert_rejected_with_zero_writes(booking, "request type 'Needs Classification'")


def test_new_booking_subject_cannot_bypass_persisted_quote_classification(booking):
    """The draft panel is also shown for any subject containing 'new booking';
    the command must still go by the persisted classification."""
    engine, group, intake = booking
    with engine.begin() as conn:
        conn.execute(text("update order_intake set source_subject='New Booking 4x40HC' where id=:i"), {"i": intake})
    _classify(intake, "Quote Request", group)
    _assert_rejected_with_zero_writes(booking, "request type 'Quote Request'")


@pytest.mark.parametrize("pointer", ["last_intake_id", "created_from_intake_id"])
@pytest.mark.parametrize("request_type", ["Cancellation", "Quote Request"])
def test_inconsistent_request_type_on_draft_source_intake_rejects_first_approval(booking, pointer, request_type):
    """The approving intake says New Booking, but another intake the draft
    records as its origin or latest message was classified otherwise."""
    engine, group, _ = booking
    other = _second_intake(booking, "Pending Order Reply")
    _classify(other, request_type, group)
    with engine.begin() as conn:
        conn.execute(text(f"update order_intake_drafts set {pointer}=:o where conversation_key=:g"),
                     {"o": other, "g": group})
    _assert_rejected_with_zero_writes(booking, f"request type '{request_type}'")


def test_new_booking_via_real_classification_writer_approves(booking):
    engine, group, intake = booking
    _classify(intake, "New Booking", group)
    result = approve(booking)
    assert set(result.load_ids_by_slot) == {1, 2, 3, 4} and len(result.created_load_ids) == 4


def test_pending_order_reply_intake_on_new_booking_draft_approves(booking):
    """A customer reply merged into the pending draft is persisted as
    'Pending Order Reply' by the Inbox render path and may approve."""
    engine, group, intake = booking
    reply = _second_intake(booking, "Booking Update")
    with engine.begin() as conn:
        # Mirrors the pages_app/operations_inbox.py pending-reply update.
        conn.execute(text("""
            update order_intake set request_type = 'Pending Order Reply', review_status = 'Open',
                conversation_key = :g where id = :r
        """), {"g": group, "r": reply})
        conn.execute(text("update order_intake_drafts set last_intake_id=:r where conversation_key=:g"),
                     {"r": reply, "g": group})
    result = approve_container_movements(
        actor=DISPATCHER, intake_id=reply, conversation_key=group, expected_quantity=4,
    )
    assert len(result.created_load_ids) == 4
    with engine.connect() as conn:
        linked = conn.execute(text("select linked_load_id from order_intake where id=:r"), {"r": reply}).scalar_one()
        untouched = conn.execute(text("select linked_load_id from order_intake where id=:i"), {"i": intake}).scalar_one()
    assert linked == result.load_ids_by_slot[1] and untouched is None


def test_exact_retry_after_later_reclassification_returns_ids_with_zero_writes(booking):
    _, group, intake = booking
    first = _approved(booking)
    _classify(intake, "Booking Update", group, matched_load_id=first.load_ids_by_slot[1])
    before = snapshot(booking)
    retry = approve(booking)
    assert retry.load_ids_by_slot == first.load_ids_by_slot and retry.created_load_ids == ()
    assert snapshot(booking) == before


def test_command_accepts_no_caller_supplied_request_type():
    import inspect

    assert "request_type" not in inspect.signature(approve_container_movements).parameters


# --- PR #28: Initial Order Request stage after revisiting the original email ---

_ORIGINAL_SUBJECT = "New Booking - 4 x 40HC"


def _unconfirm(booking):
    engine, group, _ = booking
    with engine.begin() as conn:
        conn.execute(text("""
            update order_intake_drafts set dispatcher_confirmed_at = null, container_qty = null,
                request_stage = 'New Booking', draft_status = 'Needs Details'
            where conversation_key = :g
        """), {"g": group})


def _dispatcher_confirms(booking):
    """The panel's 'Save Latest Agreed Draft Details' call."""
    from services.operations_inbox_service import update_pending_order_draft_fields

    _, group, intake = booking
    assert update_pending_order_draft_fields(
        conversation_key=group,
        fields={"customer": "Synthetic Shipper", "booking_number": group, "service_flow": "Export",
                "container_size": "40HC", "container_qty": 4},
        last_intake_id=intake, latest_subject=_ORIGINAL_SUBJECT, latest_sender="dispatch@example.invalid",
        request_stage="Dispatcher Confirmed Draft", dispatcher_confirmed=True,
    )


def _revisit_original_email(booking):
    """What the Inbox email view runs for the original (non-reply) booking
    email: the page's own parsed-field mapping and stage expression, then the
    canonical draft-merge writer."""
    from pages_app.operations_inbox import _ops_pending_draft_fields_from_parsed
    from services.operations_inbox_service import update_pending_order_draft_fields

    _, group, intake = booking
    parsed = {"Customer": "Synthetic Shipper", "Booking Number": group, "TYPE": "Export",
              "Size": "40HC", "Container Qty": "4"}
    fields = _ops_pending_draft_fields_from_parsed(parsed)
    subject = _ORIGINAL_SUBJECT
    request_stage = (
        "Pending Order Reply" if subject.lower().startswith(("re:", "fw:", "fwd:")) else "Initial Order Request"
    )
    update_pending_order_draft_fields(
        conversation_key=group, fields=fields, last_intake_id=intake,
        latest_subject=subject, latest_sender="customer@example.invalid", request_stage=request_stage,
    )


def _draft(booking):
    engine, group, _ = booking
    with engine.connect() as conn:
        return conn.execute(text("""
            select request_stage, draft_status, dispatcher_confirmed_at, container_qty, created_load_id
            from order_intake_drafts where conversation_key = :g
        """), {"g": group}).mappings().one()


@pytest.fixture
def revisited(booking):
    """Confirmed by the dispatcher, then the original email is viewed again."""
    _unconfirm(booking)
    _dispatcher_confirms(booking)
    assert _draft(booking)["request_stage"] == "Dispatcher Confirmed Draft"
    _revisit_original_email(booking)
    draft = _draft(booking)
    assert draft["request_stage"] == "Initial Order Request"
    assert draft["dispatcher_confirmed_at"] is not None and draft["container_qty"] == 4
    return booking


def test_confirmed_draft_remains_approvable_after_revisiting_original_email(revisited):
    result = approve(revisited)
    assert set(result.load_ids_by_slot) == {1, 2, 3, 4} and len(result.created_load_ids) == 4
    assert _draft(revisited)["created_load_id"] == result.load_ids_by_slot[1]


def test_unconfirmed_draft_with_initial_order_request_stage_remains_blocked(booking):
    _unconfirm(booking)
    _revisit_original_email(booking)
    draft = _draft(booking)
    assert draft["request_stage"] == "Initial Order Request" and draft["dispatcher_confirmed_at"] is None
    _assert_rejected_with_zero_writes(booking, "Confirm the current movement quantity")


@pytest.mark.parametrize("request_type", [
    "Quote Request", "Cancellation", "Booking Update", "Billing", "POD Request",
])
def test_revisited_draft_with_ineligible_request_type_remains_blocked(revisited, request_type):
    _, group, intake = revisited
    _classify(intake, request_type, group)
    _assert_rejected_with_zero_writes(revisited, f"request type '{request_type}'")


@pytest.mark.parametrize("table, column, value, match", [
    ("order_intake", "review_status", "Order Cancelled", "review status 'Order Cancelled'"),
    ("order_intake", "review_status", "Closed", "review status 'Closed'"),
    ("order_intake", "review_status", "Order Created", "review status 'Order Created'"),
    ("order_intake", "intake_status", "Created Load", "intake status 'Created Load'"),
    ("order_intake", "intake_status", "Rejected", "intake status 'Rejected'"),
    ("order_intake_drafts", "draft_status", "Cancelled", "draft status 'Cancelled'"),
])
def test_revisited_draft_with_cancelled_or_terminal_state_remains_blocked(revisited, table, column, value, match):
    _set(revisited, table, column, value)
    _assert_rejected_with_zero_writes(revisited, match)


def test_revisited_draft_with_linked_intake_remains_blocked(revisited):
    engine, _, intake = revisited
    manual = DispatchDatabaseClient().add_row({"Booking Number": "QA-MANUAL-REVISIT"}).id
    with engine.begin() as conn:
        conn.execute(text("update order_intake set linked_load_id=:m where id=:i"), {"m": manual, "i": intake})
    _assert_rejected_with_zero_writes(revisited, "already linked to load")


def test_exact_retry_after_revisiting_original_email_is_idempotent(revisited):
    first = approve(revisited)
    _revisit_original_email(revisited)  # merge skips drafts with a created load
    before = snapshot(revisited)
    retry = approve(revisited)
    assert retry.load_ids_by_slot == first.load_ids_by_slot and retry.created_load_ids == ()
    assert snapshot(revisited) == before
