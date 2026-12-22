"""Permanent regression test for CASE-006 - One Booking with Four
Containers (RICGX1235800 / Continental Industries Group). Skipped unless
INBOX_CERTIFICATION_DATABASE_URL points at a scratch database (same
opt-in gate as tests/test_migration_runner.py).

Scope note (see case.yaml): the booking-level pending draft
(order_intake_drafts row) is only ever created by a dispatcher clicking a
button in pages_app/operations_inbox.py, never by the automated
sync_operations_email_engine pipeline this harness drives. So this file
certifies two things separately:
  1. Automated intake correctly parses container_qty=4/size=40HC and keeps
     New Booking classification despite passive BOL/invoice language.
  2. approve_container_movements (the dispatcher-confirmed child-load
     creation function) is idempotent and creates exactly 4 correctly
     sequenced child loads - called directly, simulating dispatcher
     confirmation the same way CASE-001..005 simulate order approval via
     create_load_from_inbox_item.
"""
import os

import pytest
from sqlalchemy import text

from application.auth.models import Role
from application.work_items.movement_commands import approve_container_movements

from tests.auth_support import human_actor
from tests.integration.operations_inbox.harness import (
    ensure_app_user,
    require_scratch_database_url,
    run_case,
    scratch_database,
)

CASE_ID = "CASE-006"

pytestmark = pytest.mark.skipif(
    not os.environ.get("INBOX_CERTIFICATION_DATABASE_URL"),
    reason=(
        "Requires INBOX_CERTIFICATION_DATABASE_URL pointing at an empty, "
        "disposable PostgreSQL database. Never set this to the app's real "
        "DATABASE_URL."
    ),
)

DRAFT = {
    "service_flow": "Export",
    "booking_number": "RICGX1235800",
    "reference_number": "SO217089a/C25749C",
    "customer": "CONTINENTAL INDUSTRIES GROUP",
    "full_return_terminal": "Bayport Terminal",
    "empty_pickup_location": "CONGLOBAL-LA PORTE",
    "container_size": "40HC",
    "commodity": "RESIN NON HAZ",
}


def _approve(intake_id, fields):
    from db_client import transaction

    with transaction() as conn:
        conn.execute(text("""
            insert into order_intake_drafts (
                conversation_key, created_from_intake_id, last_intake_id,
                container_qty, dispatcher_confirmed_at, customer, booking_number,
                reference_number, service_flow, container_size, full_return_terminal,
                empty_pickup_location, commodity
            ) values (
                :booking_number, :intake_id, :intake_id, 4, now(), :customer, :booking_number,
                :reference_number, :service_flow, :container_size, :full_return_terminal,
                :empty_pickup_location, :commodity
            )
        """), {**fields, "intake_id": intake_id})
    # LC-01B.1: a human session with a current account in the scratch database.
    from db_client import get_engine

    ensure_app_user(get_engine(require_scratch_database_url()), "case006@example.invalid", "dispatcher")
    return approve_container_movements(
        actor=human_actor("case006@example.invalid", Role.DISPATCHER),
        intake_id=intake_id, conversation_key=fields["booking_number"], expected_quantity=4,
    )


def test_case_006_passes_clean():
    report = run_case(CASE_ID)
    assert report.comparison["exact_record_pass"], report.comparison["diffs"]


def test_case_006_rerun_creates_no_duplicates():
    report = run_case(CASE_ID)
    assert report.duplicate_protection == "PASS"
    assert report.row_count_after_rerun == report.row_count_first_run


def test_case_006_is_deterministic_across_independent_runs():
    first = run_case(CASE_ID)
    second = run_case(CASE_ID)
    assert first.comparison["exact_record_pass"] == second.comparison["exact_record_pass"]
    assert first.actual["intent"] == second.actual["intent"] == "New Booking"
    assert first.actual["container_count"] == second.actual["container_count"] == 4


def test_case_006_quantity_is_not_read_as_a_container_number():
    """Locks in the case's hard rule: the stated quantity (4) must never be
    treated as a physical container number, and no container number should
    be invented before the carrier issues one."""
    report = run_case(CASE_ID)
    assert report.actual["container_count"] == 4
    assert report.actual["containers"] == []
    assert report.actual["booking_number"] == "RICGX1235800"


def test_case_006_child_load_creation_is_idempotent_and_creates_exactly_four():
    report = run_case(CASE_ID)
    intake_id = report.actual["_row_ids"][0]
    url = require_scratch_database_url()

    with scratch_database(url):
        import db_client
        first = _approve(intake_id, DRAFT)
        assert len(first.created_load_ids) == len(set(first.created_load_ids)) == 4

        loads_df = db_client.read_df(
            """
            select container_sequence, container_total, is_placeholder_container, container_number, status
            from loads
            where parent_booking_key = :key
            order by container_sequence
            """,
            {"key": "RICGX1235800"},
        )
        assert list(loads_df["container_sequence"]) == [1, 2, 3, 4]
        assert (loads_df["container_total"] == 4).all()
        assert loads_df["is_placeholder_container"].all()
        assert loads_df["container_number"].isna().all()

        second = approve_container_movements(
            actor=human_actor("case006@example.invalid", Role.DISPATCHER),
            intake_id=intake_id, conversation_key=DRAFT["booking_number"], expected_quantity=4,
        )
        assert second.created_load_ids == ()
        assert second.load_ids_by_slot == first.load_ids_by_slot


def test_case_006_full_return_terminal_survives_the_real_production_path():
    """Codex found that the sub-test above proves nothing about Full Return
    Terminal propagation, because DRAFT hand-types the value instead of
    deriving it from the real parser/persisted-data output. This test
    replaces that mask: it reads the real, persisted order_intake row this
    email produced, confirms the parser actually captured Full Return
    Terminal from "FULL RETURN: Bayport Terminal" in the source email, then
    projects a draft the same way pages_app/operations_inbox.py's real
    projection does (parsed.get("Full Return Terminal") ->
    draft["full_return_terminal"]) instead of hand-typing the string, and
    proves that projected value survives all the way through
    approve_container_movements' persisted loads."""
    report = run_case(CASE_ID)
    intake_id = report.actual["_row_ids"][0]
    url = require_scratch_database_url()

    with scratch_database(url):
        import db_client

        row = db_client.read_df(
            "select parsed_data from order_intake where id = :id",
            {"id": intake_id},
        ).iloc[0]
        parsed_data = row["parsed_data"]
        if isinstance(parsed_data, str):
            import json

            parsed_data = json.loads(parsed_data)

        # 1. Parsed value exists - the real parser captured it from the
        # source email, nothing hand-typed.
        assert parsed_data.get("Full Return Terminal") == "Bayport Terminal"

        # 2. Draft projection - same mapping pages_app/operations_inbox.py
        # uses (parsed.get("Full Return Terminal") -> draft key), not a
        # literal string.
        production_equivalent_draft = dict(DRAFT)
        production_equivalent_draft["full_return_terminal"] = parsed_data.get("Full Return Terminal")
        assert production_equivalent_draft["full_return_terminal"] == "Bayport Terminal"

        db_client.execute(
            "delete from loads where parent_booking_key = :key",
            {"key": "RICGX1235800"},
        )

        # 3/4. create/update payload + persisted load field.
        result = _approve(intake_id, production_equivalent_draft)
        assert len(result.created_load_ids) == 4

        loads_df = db_client.read_df(
            "select full_return_terminal from loads where parent_booking_key = :key",
            {"key": "RICGX1235800"},
        )
        assert (loads_df["full_return_terminal"] == "Bayport Terminal").all()

        total_df = db_client.read_df(
            "select count(*)::int as total from loads where parent_booking_key = :key",
            {"key": "RICGX1235800"},
        )
        assert total_df.iloc[0]["total"] == 4

        # Cleanup so other tests/reruns of this file start from a clean slate.
        db_client.execute(
            "delete from loads where parent_booking_key = :key",
            {"key": "RICGX1235800"},
        )
