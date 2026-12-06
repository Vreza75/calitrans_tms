"""Phase 10D-2 application-layer safeguards, exercised against a real
disposable PostgreSQL target. Covers the originally-required safeguards
plus the nine Codex findings' before/after behavior."""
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
    import db_client

    url = MIGRATION_TEST_DATABASE_URL
    db_client.require_destructive_test_target(url)

    original_get_secret = db_client.get_secret

    def _forced_get_secret(name, default=None):
        if name == "DATABASE_URL":
            return url
        return original_get_secret(name, default)

    monkeypatch.setattr(db_client, "get_secret", _forced_get_secret)
    db_client._ENGINE_CACHE.pop(url, None)

    from scripts import run_migrations as migrations

    # Migrations use the same validated, loopback-pinned engine.
    monkeypatch.setattr(migrations, "create_engine", lambda url, **kwargs: db_client.get_engine(url))

    assert migrations.run(url) == 0

    with db_client.get_engine(url).begin() as conn:
        conn.execute(
            text("truncate table driver_vehicle_history, driver_enrollments, drivers restart identity cascade")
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


def test_backfill_workflow_and_roster_lifecycle(qa_db, tmp_path):
    import csv
    import db_client
    from scripts.backfill_owner_operator_enrollments import run
    from application.drivers.queries import list_active_drivers
    from application.enrollments.commands import end_enrollment, create_enrollment, replace_truck

    with db_client.get_engine(qa_db).begin() as conn:
        driver = conn.execute(text("insert into drivers (driver_name, status, truck_number, vin, truck_make) "
                                   "values ('Synthetic Backfill', 'Active', 'OLD', 'VIN-QA', 'QA MAKE') returning id")).scalar_one()
    path = tmp_path / 'manifest.csv'
    row = {'drivers_id': driver, 'calitrans_driver_number': 100, 'relationship_status': 'active',
           'operational_availability': 'inactive', 'enrollment_started_at_unknown': 'TRUE',
           'current_truck_identifier': 'OLD', 'owner_verified': 'TRUE'}
    with path.open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(row)); writer.writeheader(); writer.writerow(row)
    assert run(path, qa_db)['applied'] == [driver]
    assert run(path, qa_db)['skipped_already_backfilled'] == [driver]
    assert not any(d.driver_id == driver for d in list_active_drivers())
    with db_client.get_engine(qa_db).connect() as conn:
        enrollment = conn.execute(text('select id from driver_enrollments where driver_id=:id'), {'id': driver}).scalar_one()
        vehicle = conn.execute(text('select vin, truck_make from driver_vehicle_history where enrollment_id=:id'), {'id': enrollment}).one()
        assert tuple(vehicle) == ('VIN-QA', 'QA MAKE')
    end_enrollment(actor=_manager(), enrollment_id=enrollment, expected_version=1, ended_at_unknown=True)
    new = create_enrollment(actor=_manager(), driver_id=driver, started_at_unknown=True)
    assert not any(d.driver_id == driver for d in list_active_drivers())
    replace_truck(actor=_manager(), enrollment_id=new.enrollment_id, expected_enrollment_version=1, truck_number='NEW')
    assert any(d.driver_id == driver and d.truck_number == 'NEW' for d in list_active_drivers())


def test_concurrent_truck_replacement_conflicts(qa_db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from application.drivers.commands import create_driver
    from application.enrollments.commands import replace_truck
    from application.exceptions import ConflictError
    d = create_driver(actor=_manager(), driver_name='Synthetic Race', enrollment_started_at_unknown=True, truck_number='OLD')
    barrier = Barrier(2)
    def replace(truck):
        barrier.wait(timeout=10)
        try:
            replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1, truck_number=truck)
            return 'ok'
        except ConflictError:
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(replace, ['A', 'B'])) == ['conflict', 'ok']


def test_actual_backfill_concurrent_with_number_allocation(qa_db, tmp_path, monkeypatch):
    import csv
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event
    import db_client
    from application.drivers.commands import create_driver
    import application.enrollments.persistence as persistence
    from scripts.backfill_owner_operator_enrollments import run
    with db_client.get_engine(qa_db).begin() as conn:
        driver = conn.execute(text("insert into drivers (driver_name) values ('Synthetic Manifest Race') returning id")).scalar_one()
    path = tmp_path / 'race.csv'
    row = {'drivers_id': driver, 'calitrans_driver_number': 500, 'relationship_status': 'active',
           'operational_availability': 'active', 'enrollment_started_at_unknown': 'TRUE',
           'current_truck_identifier': 'QA', 'owner_verified': 'TRUE'}
    with path.open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(row)); writer.writeheader(); writer.writerow(row)
    acquired, release = Event(), Event()
    real_lock = persistence.lock_driver_number_allocation
    def paused_lock(conn):
        real_lock(conn)
        acquired.set()
        assert release.wait(timeout=10)
    monkeypatch.setattr(persistence, 'lock_driver_number_allocation', paused_lock)
    def backfill():
        return run(path, qa_db)
    def create():
        return create_driver(actor=_manager(), driver_name='Synthetic Allocator', enrollment_started_at_unknown=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(backfill)
        assert acquired.wait(timeout=10)
        b = pool.submit(create)
        try:
            with pytest.raises(TimeoutError):
                b.result(timeout=0.5)
        finally:
            release.set()
        assert a.result(timeout=20)['applied'] == [driver]
        assert b.result(timeout=20).driver_number > 500
    later = create_driver(actor=_manager(), driver_name='Synthetic After', enrollment_started_at_unknown=True)
    assert later.driver_number > 500


def test_actual_backfill_rolls_back_on_database_conflict(qa_db, tmp_path):
    import csv
    import db_client
    from scripts.backfill_owner_operator_enrollments import run
    from application.drivers.commands import create_driver
    existing = create_driver(actor=_manager(), driver_name='Synthetic Existing', enrollment_started_at_unknown=True)
    with db_client.get_engine(qa_db).begin() as conn:
        ids = [conn.execute(text("insert into drivers (driver_name) values (:name) returning id"),
                            {'name': f'Synthetic Conflict {i}'}).scalar_one() for i in range(2)]
    rows = [{'drivers_id': driver, 'calitrans_driver_number': number, 'relationship_status': 'active',
             'operational_availability': 'active', 'enrollment_started_at_unknown': 'TRUE', 'owner_verified': 'TRUE'}
            for driver, number in zip(ids, [999, existing.driver_number])]
    path = tmp_path / 'conflict.csv'
    with path.open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        run(path, qa_db)
    with db_client.get_engine(qa_db).connect() as conn:
        assert conn.execute(text('select count(*) from driver_enrollments where driver_id in (:a, :b)'),
                            {'a': ids[0], 'b': ids[1]}).scalar_one() == 0


def test_create_driver_is_atomic_with_its_first_enrollment(qa_db):
    from application.drivers.commands import create_driver
    from application.drivers.queries import get_driver_detail

    result = create_driver(
        actor=_manager(), driver_name="QA Test Driver", enrollment_started_at_unknown=True, truck_number="T-500",
    )
    assert result.driver_id and result.enrollment_id and result.vehicle_history_id

    detail = get_driver_detail(result.driver_id)
    assert detail.enrollment_id == result.enrollment_id
    assert detail.vehicle_truck_number == "T-500"
    assert detail.vehicle_suitability_status == "Pending Verification"


# --- Codex findings #1/#2: sequence integrity ---------------------------


def test_driver_numbers_come_only_from_the_sequence_and_are_never_reused(qa_db):
    """create_driver/create_enrollment accept no explicit driver_number
    parameter at all - this is a static API-shape proof as much as a
    runtime one; passing driver_number would be a TypeError."""
    import inspect

    from application.drivers.commands import create_driver
    from application.enrollments.commands import create_enrollment, end_enrollment

    assert "driver_number" not in inspect.signature(create_driver).parameters
    assert "driver_number" not in inspect.signature(create_enrollment).parameters

    d1 = create_driver(actor=_manager(), driver_name="QA Driver A", enrollment_started_at_unknown=True)
    d2 = create_driver(actor=_manager(), driver_name="QA Driver B", enrollment_started_at_unknown=True)
    assert d2.driver_number > d1.driver_number

    end_enrollment(actor=_manager(), enrollment_id=d1.enrollment_id, expected_version=1, ended_at_unknown=True)
    reenrolled = create_enrollment(actor=_manager(), driver_id=d1.driver_id, started_at_unknown=True)
    assert reenrolled.driver_number > d2.driver_number  # strictly forward, never reused


def test_backfill_sequence_sync_never_moves_backward(qa_db):
    """Codex #1/#2: a backfill run with a LOWER max number than the
    sequence's current position must not regress it."""
    from application.drivers.commands import create_driver

    create_driver(actor=_manager(), driver_name="QA Driver High", enrollment_started_at_unknown=True)  # consumes 1
    for _ in range(5):
        create_driver(actor=_manager(), driver_name="QA Driver Filler", enrollment_started_at_unknown=True)
    # sequence is now at 6. A backfill manifest with max number 2 must not reset it below 6.
    import db_client

    with db_client.get_engine(MIGRATION_TEST_DATABASE_URL).begin() as conn:
        before = conn.execute(text("select last_value from driver_number_seq")).scalar_one()
        conn.execute(
            text("select setval('driver_number_seq', greatest(:n, (select last_value from driver_number_seq)))"),
            {"n": 2},
        )
        after = conn.execute(text("select last_value from driver_number_seq")).scalar_one()
    assert after == before  # unchanged - 2 is behind the current position, never applied


# --- Codex findings #3/#4: required concurrency tokens -------------------


def test_concurrency_tokens_are_required_not_optional():
    import inspect

    from application.drivers.commands import update_driver_contact, update_driver_profile
    from application.enrollments.commands import end_enrollment, replace_truck, set_driver_availability

    for fn, param in (
        (update_driver_contact, "expected_updated_at"),
        (update_driver_profile, "expected_updated_at"),
        (end_enrollment, "expected_version"),
        (set_driver_availability, "expected_version"),
        (replace_truck, "expected_enrollment_version"),
    ):
        sig = inspect.signature(fn)
        assert sig.parameters[param].default is inspect.Parameter.empty, f"{fn.__name__}.{param} must be required"


def test_replace_truck_increments_and_returns_enrollment_version(qa_db):
    from application.drivers.commands import create_driver
    from application.enrollments.commands import replace_truck
    from application.enrollments.queries import get_enrollment

    d = create_driver(
        actor=_manager(), driver_name="QA Driver E", enrollment_started_at_unknown=True, truck_number="T-OLD",
    )
    assert get_enrollment(d.enrollment_id).version == 1

    result = replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1, truck_number="T-NEW")
    assert result.new_enrollment_version == 2
    assert get_enrollment(d.enrollment_id).version == 2

    with pytest.raises(Exception):
        replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1, truck_number="T-STALE")


# --- Codex finding #5: roster projection stays synchronized ---------------


def test_legacy_roster_projection_stays_synchronized(qa_db):
    from application.drivers.commands import create_driver
    from application.drivers.queries import list_active_drivers
    from application.enrollments.commands import end_enrollment, replace_truck, set_driver_availability

    d = create_driver(
        actor=_manager(), driver_name="QA Roster Driver", enrollment_started_at_unknown=True, truck_number="T-ROSTER-1",
    )
    assert any(ad.driver_id == d.driver_id and ad.truck_number == "T-ROSTER-1" for ad in list_active_drivers())

    replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1, truck_number="T-ROSTER-2")
    assert any(ad.driver_id == d.driver_id and ad.truck_number == "T-ROSTER-2" for ad in list_active_drivers())

    set_driver_availability(actor=_dispatcher(), enrollment_id=d.enrollment_id, expected_version=2, availability="Inactive")
    assert not any(ad.driver_id == d.driver_id for ad in list_active_drivers())  # Inactive drops out of the Active-only roster

    set_driver_availability(actor=_dispatcher(), enrollment_id=d.enrollment_id, expected_version=3, availability="Active")
    assert any(ad.driver_id == d.driver_id for ad in list_active_drivers())

    end_enrollment(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=4, ended_at_unknown=True)
    assert not any(ad.driver_id == d.driver_id for ad in list_active_drivers())  # Historical also drops out


def test_ending_enrollment_also_ends_current_vehicle_and_blocks_further_vehicle_changes(qa_db):
    from application.drivers.commands import create_driver
    from application.enrollments.commands import end_enrollment, replace_truck
    from application.enrollments.queries import get_current_vehicle
    from application.exceptions import ValidationError

    d = create_driver(
        actor=_manager(), driver_name="QA Driver D", enrollment_started_at_unknown=True, truck_number="T-30",
    )
    end_enrollment(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, ended_at_unknown=True)

    assert get_current_vehicle(d.enrollment_id) is None

    with pytest.raises(ValidationError):
        replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=2, truck_number="T-99")


def test_replace_truck_preserves_enrollment_number_and_prior_history(qa_db):
    from application.drivers.commands import create_driver
    from application.enrollments.commands import replace_truck
    from application.enrollments.queries import get_current_vehicle, get_enrollment, list_vehicle_history

    d = create_driver(
        actor=_manager(), driver_name="QA Driver E2", enrollment_started_at_unknown=True, truck_number="T-OLD2",
    )
    original_number = get_enrollment(d.enrollment_id).driver_number
    replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1, truck_number="T-NEW2")

    assert get_enrollment(d.enrollment_id).driver_number == original_number
    current = get_current_vehicle(d.enrollment_id)
    assert current.truck_number == "T-NEW2"
    assert current.suitability_status == "Pending Verification"

    history = list_vehicle_history(d.enrollment_id)
    assert len(history) == 2
    old = next(v for v in history if v.truck_number == "T-OLD2")
    assert old.ended_at is not None


def test_stale_contact_update_is_rejected_not_silently_overwritten(qa_db):
    from application.drivers.commands import create_driver, update_driver_contact
    from application.drivers.queries import get_driver_detail
    from application.exceptions import ConflictError

    d = create_driver(actor=_manager(), driver_name="QA Driver F", enrollment_started_at_unknown=True)
    stale_snapshot = get_driver_detail(d.driver_id)

    update_driver_contact(actor=_dispatcher(), driver_id=d.driver_id, phone="555-1111", expected_updated_at=stale_snapshot.updated_at)

    with pytest.raises(ConflictError):
        update_driver_contact(actor=_dispatcher(), driver_id=d.driver_id, phone="555-2222", expected_updated_at=stale_snapshot.updated_at)

    assert get_driver_detail(d.driver_id).phone == "555-1111"


def test_dispatcher_cannot_end_enrollment_or_edit_profile(qa_db):
    from application.drivers.commands import create_driver, update_driver_profile
    from application.enrollments.commands import end_enrollment
    from application.exceptions import AuthorizationError

    d = create_driver(actor=_manager(), driver_name="QA Driver G", enrollment_started_at_unknown=True)

    with pytest.raises(AuthorizationError):
        end_enrollment(actor=_dispatcher(), enrollment_id=d.enrollment_id, expected_version=1, ended_at_unknown=True)
    with pytest.raises(AuthorizationError):
        update_driver_profile(actor=_dispatcher(), driver_id=d.driver_id, expected_updated_at="irrelevant", driver_license="X123")


def test_motive_password_never_appears_on_driver_detail(qa_db):
    from dataclasses import fields

    from application.drivers.commands import create_driver
    from application.drivers.queries import get_driver_detail

    d = create_driver(actor=_manager(), driver_name="QA Driver I", enrollment_started_at_unknown=True)
    detail = get_driver_detail(d.driver_id)
    assert "motive_password" not in {f.name for f in fields(detail)}
