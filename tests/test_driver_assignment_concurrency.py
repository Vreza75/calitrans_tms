"""Regression test for Issue 2: concurrent driver assignment must not
silently let an earlier save win over a later one.

Reproduces the manual test that found the bug: Window A loads a load, then
saves Driver A. Window B loaded the SAME load *before* A's save (so it
holds the same stale row revision), then tries to save Driver B. Before
this fix, both writes went through db_client.DispatchDatabaseClient.
update_row_fields() with a blind `UPDATE ... WHERE id = :id` - whichever
write physically landed last in Postgres won, with no rejection and no
audit trail identifying the conflict.

Required contract (see application/dispatch/commands.py's
update_dispatch_assignment and db_client.py's update_row_fields):
  - A saves first: succeeds, load now shows Driver A.
  - B saves next with the stale row revision it loaded before A's save:
    rejected with ConflictError - Driver A remains in the database. No
    silent overwrite.
  - If B reloads (picks up the fresh row revision after A's save) and
    saves again: succeeds, load now shows Driver B - a genuinely later
    write is not blocked forever, only a *stale* one.

Gated behind MIGRATION_TEST_DATABASE_URL - same disposable-database
opt-in convention as tests/test_dispatch_transition_concurrency.py. Never
touches the app's configured DATABASE_URL.
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import text

from tests.auth_support import provision_synthetic_account

MIGRATION_TEST_DATABASE_URL = os.environ.get("MIGRATION_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not MIGRATION_TEST_DATABASE_URL,
    reason="Requires MIGRATION_TEST_DATABASE_URL pointing at an empty, disposable PostgreSQL database.",
)


@pytest.fixture
def scratch_db(monkeypatch):
    import config
    import db_client

    url = MIGRATION_TEST_DATABASE_URL
    configured = None
    try:
        configured = config.get_secret("DATABASE_URL")
    except Exception:
        configured = None
    if configured and configured.strip() == url.strip():
        pytest.fail("MIGRATION_TEST_DATABASE_URL is identical to the app's configured DATABASE_URL - refusing to run.")

    original_get_secret = db_client.get_secret

    def _forced_get_secret(name, default=None):
        if name == "DATABASE_URL":
            return url
        return original_get_secret(name, default)

    monkeypatch.setattr(db_client, "get_secret", _forced_get_secret)
    db_client._ENGINE_CACHE.pop(url, None)

    from scripts.run_migrations import run as run_migrations

    assert run_migrations(url) == 0

    with db_client.get_engine(url).begin() as conn:
        conn.execute(text("truncate table status_events, loads restart identity cascade"))
        # LC-01B.1: the dispatcher's current account (human commands re-read it).
        provision_synthetic_account(conn, "dispatcher@calitranscorp.com", "dispatcher")
        conn.execute(
            text(
                """
                insert into loads (id, type, status, port, driver_name, truck_assigned, booking_number)
                values (1, 'Import', 'Ready to Dispatch', 'Bayport', '', '', 'CONCURRENCY-DRIVER-1')
                """
            )
        )

    yield url

    db_client._ENGINE_CACHE.pop(url, None)


def _load_row(url: str) -> dict:
    import db_client

    with db_client.get_engine(url).connect() as conn:
        row = conn.execute(
            text("select driver_name, truck_assigned, updated_at, row_revision from loads where id = 1")
        ).mappings().first()
        return dict(row)


def test_stale_second_save_is_rejected_not_silently_overwritten(scratch_db):
    from application.auth.models import Role
    from tests.auth_support import human_actor
    from application.dispatch.commands import update_dispatch_assignment
    from application.exceptions import ConflictError

    principal = human_actor("dispatcher@calitranscorp.com", Role.DISPATCHER)

    # Both windows load the row before either saves - same starting
    # row revision, exactly like two dispatchers with the same load open.
    stale_snapshot = _load_row(scratch_db)

    # Window A saves Driver A first.
    update_dispatch_assignment(
        actor=principal,
        load_id=1,
        updates={"Driver Name": "Driver A"},
        expected_row_revision=stale_snapshot["row_revision"],
        expected_driver=stale_snapshot["driver_name"] or "",  # LC-01B.2
        expected_truck=stale_snapshot["truck_assigned"] or "",
    )

    after_a = _load_row(scratch_db)
    assert after_a["driver_name"] == "Driver A"
    assert after_a["row_revision"] == stale_snapshot["row_revision"] + 1

    # Window B saves Driver B using the SAME stale row revision it loaded
    # before A's save (it never reloaded) - must be rejected, not silently
    # overwrite Driver A.
    with pytest.raises(ConflictError):
        update_dispatch_assignment(
            actor=principal,
            load_id=1,
            updates={"Driver Name": "Driver B"},
            expected_row_revision=stale_snapshot["row_revision"],
            expected_driver=stale_snapshot["driver_name"] or "",  # LC-01B.2
            expected_truck=stale_snapshot["truck_assigned"] or "",
        )

    after_b_rejected = _load_row(scratch_db)
    assert after_b_rejected["driver_name"] == "Driver A", "Stale write must not overwrite the winning save."


def test_reloaded_second_save_succeeds_and_becomes_final(scratch_db):
    """A later write is only blocked while it targets a stale
    row revision - once Window B reloads (picks up A's fresh revision)
    and saves again, B legitimately becomes the final assignment."""
    from application.auth.models import Role
    from tests.auth_support import human_actor
    from application.dispatch.commands import update_dispatch_assignment

    principal = human_actor("dispatcher@calitranscorp.com", Role.DISPATCHER)

    stale_snapshot = _load_row(scratch_db)
    update_dispatch_assignment(
        actor=principal,
        load_id=1,
        updates={"Driver Name": "Driver A"},
        expected_row_revision=stale_snapshot["row_revision"],
        expected_driver=stale_snapshot["driver_name"] or "",  # LC-01B.2
        expected_truck=stale_snapshot["truck_assigned"] or "",
    )

    fresh_snapshot = _load_row(scratch_db)
    update_dispatch_assignment(
        actor=principal,
        load_id=1,
        updates={"Driver Name": "Driver B"},
        expected_row_revision=fresh_snapshot["row_revision"],
        expected_driver=fresh_snapshot["driver_name"] or "",  # LC-01B.2
        expected_truck=fresh_snapshot["truck_assigned"] or "",
    )

    final_row = _load_row(scratch_db)
    assert final_row["driver_name"] == "Driver B"


def test_driver_only_update_writes_an_audit_row_identifying_actor_and_change(scratch_db):
    """Previously driver/truck-only updates (no status change) left no
    status_events row at all - no actor, no old/new driver anywhere."""
    import db_client
    from application.auth.models import Role
    from tests.auth_support import human_actor
    from application.dispatch.commands import update_dispatch_assignment

    principal = human_actor("dispatcher@calitranscorp.com", Role.DISPATCHER)
    stale_snapshot = _load_row(scratch_db)

    update_dispatch_assignment(
        actor=principal,
        load_id=1,
        updates={"Driver Name": "Driver A"},
        expected_row_revision=stale_snapshot["row_revision"],
        expected_driver=stale_snapshot["driver_name"] or "",  # LC-01B.2
        expected_truck=stale_snapshot["truck_assigned"] or "",
    )

    with db_client.get_engine(scratch_db).connect() as conn:
        events = conn.execute(
            text("select notes, created_by from status_events where load_id = 1 order by id")
        ).mappings().all()

    assert events, "Driver-only assignment must write an audit row."
    last_event = events[-1]
    assert "Driver A" in last_event["notes"]
    assert last_event["created_by"] == "dispatcher@calitranscorp.com"
