"""Phase 10D-2 application-layer safeguards, exercised against a real
disposable PostgreSQL target (same MIGRATION_TEST_DATABASE_URL opt-in
convention as tests/test_dispatch_transition_concurrency.py). Covers the
required safeguards: atomic driver/enrollment creation, unique non-reused
driver numbers, one active enrollment per person, ended enrollments
cannot keep a current vehicle record, truck replacement preserves
enrollment number and history, and stale/unauthorized mutations are
rejected."""
from __future__ import annotations

import os

import pytest
from sqlalchemy import text

MIGRATION_TEST_DATABASE_URL = os.environ.get("MIGRATION_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not MIGRATION_TEST_DATABASE_URL,
    reason="Requires MIGRATION_TEST_DATABASE_URL pointing at an empty, disposable PostgreSQL database.",
)


@pytest.fixture
def qa_db(monkeypatch):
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
        conn.execute(
            text(
                "truncate table driver_vehicle_history, driver_enrollments, drivers restart identity cascade"
            )
        )
        conn.execute(text("alter sequence driver_number_seq restart with 1"))

    yield url

    db_client._ENGINE_CACHE.pop(url, None)


def _manager():
    from application.auth.models import AuthenticatedActor, Role

    return AuthenticatedActor(actor="manager@calitranscorp.com", role=Role.MANAGER)


def _dispatcher():
    from application.auth.models import AuthenticatedActor, Role

    return AuthenticatedActor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER)


def test_create_driver_is_atomic_with_its_first_enrollment(qa_db):
    from application.drivers.commands import create_driver

    result = create_driver(
        actor=_manager(), driver_name="QA Test Driver", driver_number=500,
        enrollment_started_at_unknown=True, truck_number="T-500",
    )
    assert result.driver_id and result.enrollment_id and result.vehicle_history_id
    assert result.driver_number == 500

    from application.drivers.queries import get_driver_detail

    detail = get_driver_detail(result.driver_id)
    assert detail.enrollment_id == result.enrollment_id
    assert detail.vehicle_truck_number == "T-500"
    assert detail.vehicle_suitability_status == "Pending Verification"


def test_driver_numbers_are_unique_and_never_reused(qa_db):
    from application.drivers.commands import create_driver
    from application.enrollments.commands import create_enrollment, end_enrollment
    from application.exceptions import ConflictError

    d1 = create_driver(actor=_manager(), driver_name="QA Driver A", driver_number=10, enrollment_started_at_unknown=True)
    create_driver(actor=_manager(), driver_name="QA Driver B", enrollment_started_at_unknown=True)  # auto-numbered via sequence

    with pytest.raises(ConflictError):
        create_enrollment(actor=_manager(), driver_id=d1.driver_id, driver_number=10, started_at_unknown=True)

    end_enrollment(actor=_manager(), enrollment_id=d1.enrollment_id, expected_version=1, ended_at_unknown=True)
    with pytest.raises(ConflictError):
        create_enrollment(actor=_manager(), driver_id=d1.driver_id, driver_number=10, started_at_unknown=True)


def test_one_active_enrollment_per_driver(qa_db):
    from application.drivers.commands import create_driver
    from application.enrollments.commands import create_enrollment
    from application.exceptions import ConflictError

    d = create_driver(actor=_manager(), driver_name="QA Driver C", driver_number=20, enrollment_started_at_unknown=True)

    with pytest.raises(ConflictError):
        create_enrollment(actor=_manager(), driver_id=d.driver_id, driver_number=21, started_at_unknown=True)


def test_ending_enrollment_also_ends_current_vehicle_and_blocks_further_vehicle_changes(qa_db):
    from application.enrollments.commands import end_enrollment, replace_truck
    from application.drivers.commands import create_driver
    from application.enrollments.queries import get_current_vehicle
    from application.exceptions import ValidationError

    d = create_driver(
        actor=_manager(), driver_name="QA Driver D", driver_number=30,
        enrollment_started_at_unknown=True, truck_number="T-30",
    )
    end_enrollment(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, ended_at_unknown=True)

    assert get_current_vehicle(d.enrollment_id) is None  # ended, no longer "current"

    with pytest.raises(ValidationError):
        replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=2, truck_number="T-99")


def test_replace_truck_preserves_enrollment_number_and_prior_history(qa_db):
    from application.drivers.commands import create_driver
    from application.enrollments.commands import replace_truck
    from application.enrollments.queries import get_current_vehicle, list_vehicle_history, get_enrollment

    d = create_driver(
        actor=_manager(), driver_name="QA Driver E", driver_number=40,
        enrollment_started_at_unknown=True, truck_number="T-OLD",
    )
    replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1, truck_number="T-NEW")

    assert get_enrollment(d.enrollment_id).driver_number == 40  # unchanged
    current = get_current_vehicle(d.enrollment_id)
    assert current.truck_number == "T-NEW"
    assert current.suitability_status == "Pending Verification"  # never inherits prior truck's status

    history = list_vehicle_history(d.enrollment_id)
    assert len(history) == 2
    old = next(v for v in history if v.truck_number == "T-OLD")
    assert old.ended_at is not None


def test_stale_contact_update_is_rejected_not_silently_overwritten(qa_db):
    from application.drivers.commands import create_driver, update_driver_contact
    from application.drivers.queries import get_driver_detail
    from application.exceptions import ConflictError

    d = create_driver(actor=_manager(), driver_name="QA Driver F", driver_number=50, enrollment_started_at_unknown=True)
    stale_snapshot = get_driver_detail(d.driver_id)

    update_driver_contact(actor=_dispatcher(), driver_id=d.driver_id, phone="555-1111", expected_updated_at=stale_snapshot.updated_at)

    with pytest.raises(ConflictError):
        update_driver_contact(actor=_dispatcher(), driver_id=d.driver_id, phone="555-2222", expected_updated_at=stale_snapshot.updated_at)

    assert get_driver_detail(d.driver_id).phone == "555-1111"


def test_dispatcher_cannot_end_enrollment_or_edit_profile(qa_db):
    from application.drivers.commands import create_driver, update_driver_profile
    from application.enrollments.commands import end_enrollment
    from application.exceptions import AuthorizationError

    d = create_driver(actor=_manager(), driver_name="QA Driver G", driver_number=60, enrollment_started_at_unknown=True)

    with pytest.raises(AuthorizationError):
        end_enrollment(actor=_dispatcher(), enrollment_id=d.enrollment_id, expected_version=1, ended_at_unknown=True)
    with pytest.raises(AuthorizationError):
        update_driver_profile(actor=_dispatcher(), driver_id=d.driver_id, driver_license="X123")


def test_dispatcher_can_toggle_availability_but_not_on_ended_enrollment(qa_db):
    from application.drivers.commands import create_driver
    from application.enrollments.commands import end_enrollment, set_driver_availability
    from application.exceptions import ValidationError

    d = create_driver(actor=_manager(), driver_name="QA Driver H", driver_number=70, enrollment_started_at_unknown=True)
    set_driver_availability(actor=_dispatcher(), enrollment_id=d.enrollment_id, expected_version=1, availability="Inactive")

    end_enrollment(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=2, ended_at_unknown=True)
    with pytest.raises(ValidationError):
        set_driver_availability(actor=_dispatcher(), enrollment_id=d.enrollment_id, expected_version=3, availability="Active")


def test_motive_password_never_appears_on_driver_detail(qa_db):
    from application.drivers.commands import create_driver
    from application.drivers.queries import get_driver_detail
    from dataclasses import fields

    d = create_driver(actor=_manager(), driver_name="QA Driver I", driver_number=80, enrollment_started_at_unknown=True)
    detail = get_driver_detail(d.driver_id)
    assert "motive_password" not in {f.name for f in fields(detail)}
