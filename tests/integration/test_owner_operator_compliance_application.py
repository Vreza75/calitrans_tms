"""Phase 10D-3 compliance/vehicle-suitability/eligibility safeguards,
exercised against a real disposable PostgreSQL target. Same qa_db
convention as tests/integration/test_owner_operator_enrollment_application.py
(Phase 10D-2) - a separate file, separate fixture, same pattern; nothing
here depends on or reruns that file's tests."""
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

    monkeypatch.setattr(migrations, "create_engine", lambda url, **kwargs: db_client.get_engine(url))
    assert migrations.run(url) == 0

    with db_client.get_engine(url).begin() as conn:
        conn.execute(
            text(
                "truncate table driver_compliance_alerts, driver_compliance_items, "
                "driver_vehicle_history, driver_enrollments, drivers restart identity cascade"
            )
        )
        conn.execute(text("alter sequence driver_number_seq restart with 1"))
        conn.execute(text("delete from domain_events where aggregate_type = 'driver'"))
        conn.execute(text("update compliance_item_types set is_mandatory_for_dispatch = false"))
        conn.execute(text("update compliance_requirement_configuration set approved = false"))

    yield url

    db_client._ENGINE_CACHE.pop(url, None)


def _manager():
    from application.auth.models import AuthenticatedActor, Role

    return AuthenticatedActor(actor="manager@calitranscorp.com", role=Role.MANAGER)


def _dispatcher():
    from application.auth.models import AuthenticatedActor, Role

    return AuthenticatedActor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER)


def _make_driver(qa_db, truck_number="OLD"):
    from application.drivers.commands import create_driver

    return create_driver(actor=_manager(), driver_name="Synthetic Compliance", enrollment_started_at_unknown=True,
                          truck_number=truck_number)


def test_driver_http_eligibility_summaries_and_role_projections(qa_db, monkeypatch):
    import json
    from fastapi.testclient import TestClient
    import db_client
    from api.main import app
    from application.drivers.commands import create_driver
    from application.compliance.commands import verify_vehicle_suitability, upsert_compliance_item, verify_compliance_item

    def create(name, truck):
        return create_driver(actor=_manager(), driver_name=name, enrollment_started_at_unknown=True, truck_number=truck)

    unconfigured = create('Synthetic Unconfigured', 'A')
    no_vehicle = create('Synthetic No Vehicle', None)
    pending = create('Synthetic Pending', 'B')
    rejected = create('Synthetic Rejected', 'C')
    for driver, decision in ((unconfigured, 'Verified'), (rejected, 'Rejected')):
        verify_vehicle_suitability(actor=_manager(), vehicle_history_id=driver.vehicle_history_id,
                                   expected_version=1, decision=decision)
    monkeypatch.delenv('API_AUTH_DEV_MODE', raising=False)
    monkeypatch.setenv('API_AUTH_TOKENS', json.dumps([
        {'token': role, 'actor': f'{role}@example.test', 'role': role}
        for role in ('dispatcher', 'manager', 'admin', 'accounting')
    ]))
    client = TestClient(app)
    expected = {unconfigured.driver_id: 'unconfigured', no_vehicle.driver_id: 'ineligible:NO_CURRENT_VEHICLE',
                pending.driver_id: 'ineligible:VEHICLE_UNVERIFIED', rejected.driver_id: 'ineligible:VEHICLE_REJECTED'}
    for role in ('dispatcher', 'manager', 'admin', 'accounting'):
        headers = {'Authorization': f'Bearer {role}'}
        roster_response = client.get('/api/v1/drivers', headers=headers)
        assert roster_response.status_code == 200
        roster = {row['driver_id']: row for row in roster_response.json()}
        assert set(roster) == set(expected)
        for driver_id, summary in expected.items():
            response = client.get(f'/api/v1/drivers/{driver_id}', headers=headers)
            assert response.status_code == 200
            detail = response.json()
            assert detail['eligibility_summary'] == ('restricted' if role == 'accounting' else summary)
            assert roster[driver_id]['eligibility_summary'] == detail['eligibility_summary']
            assert ('driver_license' in detail) == (role in ('manager', 'admin'))
            assert ('vehicle_vin' in roster[driver_id]) == (role in ('manager', 'admin'))

    # Synthetic QA-only configuration: verify both an explicitly approved
    # empty set and a mandatory requirement on the actual HTTP routes.
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text('update compliance_requirement_configuration set approved=true'))
    headers = {'Authorization': 'Bearer dispatcher'}
    assert client.get(f'/api/v1/drivers/{unconfigured.driver_id}', headers=headers).json()['eligibility_summary'] == 'eligible'
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("update compliance_item_types set is_mandatory_for_dispatch=true where item_type='CDL'"))
        conn.execute(text('update compliance_requirement_configuration set approved=true'))
    assert client.get(f'/api/v1/drivers/{unconfigured.driver_id}', headers=headers).json()['eligibility_summary'] == 'ineligible:CDL'
    missing_roster = {r['driver_id']: r['eligibility_summary'] for r in client.get('/api/v1/drivers', headers=headers).json()}
    assert missing_roster[unconfigured.driver_id] == 'ineligible:CDL'
    for role in ('dispatcher', 'manager', 'admin', 'accounting'):
        role_headers = {'Authorization': f'Bearer {role}'}
        summary = 'restricted' if role == 'accounting' else 'ineligible:CDL'
        assert client.get(f'/api/v1/drivers/{unconfigured.driver_id}', headers=role_headers).json()['eligibility_summary'] == summary
        assert {r['driver_id']: r['eligibility_summary'] for r in client.get('/api/v1/drivers', headers=role_headers).json()}[unconfigured.driver_id] == summary
    item = upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=unconfigured.driver_id, item_type='CDL', expires_on='2099-01-01')
    verify_compliance_item(actor=_manager(), item_id=item.item_id, expected_version=1, decision='Verified')
    assert client.get(f'/api/v1/drivers/{unconfigured.driver_id}', headers=headers).json()['eligibility_summary'] == 'eligible'
    roster = {r['driver_id']: r['eligibility_summary'] for r in client.get('/api/v1/drivers', headers=headers).json()}
    assert roster[unconfigured.driver_id] == 'eligible'
    assert roster[no_vehicle.driver_id] == 'ineligible:NO_CURRENT_VEHICLE'
    assert roster[pending.driver_id] == 'ineligible:VEHICLE_UNVERIFIED'
    assert roster[rejected.driver_id] == 'ineligible:VEHICLE_REJECTED'
    for role in ('dispatcher', 'manager', 'admin', 'accounting'):
        role_headers = {'Authorization': f'Bearer {role}'}
        summary = 'restricted' if role == 'accounting' else 'eligible'
        assert client.get(f'/api/v1/drivers/{unconfigured.driver_id}', headers=role_headers).json()['eligibility_summary'] == summary
        assert {r['driver_id']: r['eligibility_summary'] for r in client.get('/api/v1/drivers', headers=role_headers).json()}[unconfigured.driver_id] == summary

    # Defensive projection contract: even a result with no reason or item
    # categories must not turn either HTTP endpoint into a 500.
    import api.routers.drivers as driver_router
    from application.compliance.models import EligibilityResult
    for decision, summary in (('INELIGIBLE', 'ineligible'), ('UNCONFIGURED', 'unconfigured')):
        monkeypatch.setattr(driver_router, 'get_dispatch_eligibility', lambda driver_id: EligibilityResult(
            eligible=False, decision=decision, blocking_item_types=[], blocking_reasons=[]))
        response = client.get(f'/api/v1/drivers/{unconfigured.driver_id}', headers=headers)
        assert response.status_code == 200 and response.json()['eligibility_summary'] == summary
        response = client.get('/api/v1/drivers', headers=headers)
        assert response.status_code == 200 and all(r['eligibility_summary'] == summary for r in response.json())


def test_vehicle_configuration_and_replacement_eligibility(qa_db):
    import db_client
    from application.compliance.commands import verify_vehicle_suitability
    from application.compliance.queries import get_dispatch_eligibility
    from application.enrollments.commands import end_enrollment, replace_truck
    from application.drivers.commands import create_driver

    no_vehicle = create_driver(actor=_manager(), driver_name='Synthetic No Truck', enrollment_started_at_unknown=True)
    assert 'NO_CURRENT_VEHICLE' in {r.code for r in get_dispatch_eligibility(no_vehicle.driver_id).blocking_reasons}
    end_enrollment(actor=_manager(), enrollment_id=no_vehicle.enrollment_id, expected_version=1, ended_at_unknown=True)
    assert 'NO_ACTIVE_ENROLLMENT' in {r.code for r in get_dispatch_eligibility(no_vehicle.driver_id).blocking_reasons}

    d = _make_driver(qa_db)
    pending = get_dispatch_eligibility(d.driver_id)
    assert not pending.eligible and pending.decision == 'INELIGIBLE'
    assert {r.code for r in pending.blocking_reasons} == {'VEHICLE_UNVERIFIED', 'REQUIREMENTS_UNCONFIGURED'}
    verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id, expected_version=1, decision='Rejected')
    assert 'VEHICLE_REJECTED' in {r.code for r in get_dispatch_eligibility(d.driver_id).blocking_reasons}
    verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id, expected_version=2, decision='Verified')
    unconfigured = get_dispatch_eligibility(d.driver_id)
    assert unconfigured.decision == 'UNCONFIGURED' and not unconfigured.eligible
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text('update compliance_requirement_configuration set approved=true'))
        transactional = get_dispatch_eligibility(d.driver_id, conn=conn)
    eligible = get_dispatch_eligibility(d.driver_id)
    assert transactional == eligible
    assert eligible.decision == 'ELIGIBLE' and eligible.eligible
    replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1, truck_number='NEW')
    assert 'VEHICLE_UNVERIFIED' in {r.code for r in get_dispatch_eligibility(d.driver_id).blocking_reasons}


def test_rejected_expired_and_unverified_requirements_remain_visible_when_unconfigured(qa_db):
    import db_client
    from application.compliance.commands import verify_vehicle_suitability, upsert_compliance_item, verify_compliance_item
    from application.compliance.queries import get_dispatch_eligibility
    d = _make_driver(qa_db)
    verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id, expected_version=1, decision='Verified')
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("update compliance_item_types set is_mandatory_for_dispatch=true where item_type in ('CDL', 'TWIC', 'MEDICAL_CERT')"))
    missing = get_dispatch_eligibility(d.driver_id)
    assert missing.decision == 'INELIGIBLE' and not missing.eligible
    assert len([r for r in missing.blocking_reasons if r.code == 'COMPLIANCE_MISSING']) == 3
    rejected = upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type='CDL')
    verify_compliance_item(actor=_manager(), item_id=rejected.item_id, expected_version=1, decision='Rejected')
    upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type='TWIC')
    expired = upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type='MEDICAL_CERT', expires_on='2000-01-01')
    verify_compliance_item(actor=_manager(), item_id=expired.item_id, expected_version=1, decision='Verified')
    codes = {r.code for r in get_dispatch_eligibility(d.driver_id).blocking_reasons}
    assert {'COMPLIANCE_REJECTED', 'COMPLIANCE_UNVERIFIED', 'COMPLIANCE_EXPIRED', 'REQUIREMENTS_UNCONFIGURED'} <= codes


def test_transactional_eligibility_locks_vehicle_against_replacement(qa_db):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    import db_client
    from application.compliance.commands import verify_vehicle_suitability
    from application.compliance.queries import get_dispatch_eligibility
    from application.enrollments.commands import replace_truck
    d = _make_driver(qa_db)
    verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id, expected_version=1, decision='Verified')
    with db_client.get_engine(qa_db).begin() as conn:
        before = get_dispatch_eligibility(d.driver_id, conn=conn)
        assert 'VEHICLE_UNVERIFIED' not in {r.code for r in before.blocking_reasons}
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(replace_truck, actor=_manager(), enrollment_id=d.enrollment_id,
                             expected_enrollment_version=1, truck_number='NEW')
        with pytest.raises(TimeoutError):
            future.result(timeout=0.5)
    future.result(timeout=10)
    pool.shutdown()
    assert 'VEHICLE_UNVERIFIED' in {r.code for r in get_dispatch_eligibility(d.driver_id).blocking_reasons}


def test_upsert_compliance_item_starts_pending_verification_and_renewal_creates_new_row(qa_db):
    from application.compliance.commands import upsert_compliance_item, verify_compliance_item
    from application.compliance.queries import get_current_compliance_item, list_compliance_items

    d = _make_driver(qa_db)
    first = upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type="CDL",
                                    identifier="CDL-1", expires_on="2027-01-01")
    assert first.supersedes_item_id is None
    current = get_current_compliance_item(d.driver_id, "CDL")
    assert current.status == "Pending Verification"

    verify_compliance_item(actor=_manager(), item_id=first.item_id, expected_version=1, decision="Verified")

    renewal = upsert_compliance_item(expected_current_item_id=first.item_id, expected_current_version=2, actor=_manager(), driver_id=d.driver_id, item_type="CDL",
                                      identifier="CDL-2", expires_on="2028-01-01")
    assert renewal.supersedes_item_id == first.item_id
    assert renewal.item_id != first.item_id

    current = get_current_compliance_item(d.driver_id, "CDL")
    assert current.id == renewal.item_id
    assert current.status == "Pending Verification"

    history = list_compliance_items(d.driver_id, item_type="CDL")
    assert [h.id for h in history] == [renewal.item_id, first.item_id]
    assert history[1].is_current is False
    assert history[1].status == "Verified"


def test_verify_compliance_item_rejects_stale_version_and_superseded_record(qa_db):
    from application.compliance.commands import upsert_compliance_item, verify_compliance_item
    from application.exceptions import ConflictError, ValidationError

    d = _make_driver(qa_db)
    first = upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type="TWIC")

    with pytest.raises(ConflictError):
        verify_compliance_item(actor=_manager(), item_id=first.item_id, expected_version=99, decision="Verified")

    renewal = upsert_compliance_item(expected_current_item_id=first.item_id, expected_current_version=1, actor=_manager(), driver_id=d.driver_id, item_type="TWIC")
    assert renewal.supersedes_item_id == first.item_id

    with pytest.raises(ValidationError):
        verify_compliance_item(actor=_manager(), item_id=first.item_id, expected_version=2, decision="Verified")


def test_dispatcher_cannot_write_compliance_but_can_view_summary(qa_db):
    from application.auth.permissions import Permission, require_permission
    from application.compliance.commands import set_item_type_mandatory, upsert_compliance_item
    from application.exceptions import AuthorizationError

    d = _make_driver(qa_db)
    require_permission(_dispatcher(), Permission.DRIVER_COMPLIANCE_VIEW_SUMMARY)

    with pytest.raises(AuthorizationError):
        upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_dispatcher(), driver_id=d.driver_id, item_type="CDL")
    with pytest.raises(AuthorizationError):
        set_item_type_mandatory(actor=_dispatcher(), item_type="CDL", expected_is_mandatory=False, is_mandatory=True)


def test_eligibility_blocks_only_on_mandatory_item_types(qa_db):
    """Acceptance test 9 - a non-mandatory item type being expired never
    blocks; a mandatory one missing/pending/rejected/expired always does.
    Flips CDL's mandatory flag to true purely as a synthetic mechanism
    test, not a business/regulatory assertion - flipped back to false
    at the end of this test regardless of outcome."""
    from application.compliance.commands import (
        set_item_type_mandatory,
        upsert_compliance_item,
        verify_compliance_item,
        verify_vehicle_suitability,
    )
    from application.compliance.queries import get_dispatch_eligibility
    import db_client

    d = _make_driver(qa_db)

    # Empty requirements are unconfigured until explicitly approved in QA.
    result = get_dispatch_eligibility(d.driver_id)
    assert result.eligible is False
    verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id, expected_version=1, decision="Verified")
    assert get_dispatch_eligibility(d.driver_id).decision == "UNCONFIGURED"
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("update compliance_requirement_configuration set approved=true"))
    assert get_dispatch_eligibility(d.driver_id).eligible is True

    set_item_type_mandatory(actor=_manager(), item_type="CDL", expected_is_mandatory=False, is_mandatory=True)
    assert 'REQUIREMENTS_UNCONFIGURED' in {r.code for r in get_dispatch_eligibility(d.driver_id).blocking_reasons}
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("update compliance_requirement_configuration set approved=true"))
    try:
        # Missing mandatory item -> ineligible.
        result = get_dispatch_eligibility(d.driver_id)
        assert result.eligible is False
        assert result.blocking_item_types == ["CDL"]

        # Pending Verification -> still ineligible.
        cdl = upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type="CDL", expires_on="2099-01-01")
        assert get_dispatch_eligibility(d.driver_id).eligible is False

        # Verified, far future expiry -> eligible.
        verify_compliance_item(actor=_manager(), item_id=cdl.item_id, expected_version=1, decision="Verified")
        assert get_dispatch_eligibility(d.driver_id).eligible is True

        # Verified but expired -> ineligible again.
        expired = upsert_compliance_item(expected_current_item_id=cdl.item_id, expected_current_version=2, actor=_manager(), driver_id=d.driver_id, item_type="CDL", expires_on="2000-01-01")
        verify_compliance_item(actor=_manager(), item_id=expired.item_id, expected_version=1, decision="Verified")
        result = get_dispatch_eligibility(d.driver_id)
        assert result.eligible is False
        assert result.blocking_item_types == ["CDL"]

        # A non-mandatory item type (TWIC) being expired/missing/rejected never blocks.
        twic = upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type="TWIC", expires_on="2000-01-01")
        verify_compliance_item(actor=_manager(), item_id=twic.item_id, expected_version=1, decision="Rejected")
        # Re-verify CDL current (the expired one) to isolate the CDL-only block, confirm TWIC's
        # own rejected/expired state contributes nothing extra to blocking_item_types.
        assert get_dispatch_eligibility(d.driver_id).blocking_item_types == ["CDL"]
    finally:
        set_item_type_mandatory(actor=_manager(), item_type="CDL", expected_is_mandatory=True, is_mandatory=False)


def test_concurrent_first_insert_compliance_item_one_wins_one_conflicts(qa_db, monkeypatch):
    """Resource 2a (plan Sec2.4b) - two concurrent 'create the first
    compliance record for this driver+item_type' calls. When neither row
    exists yet, SELECT ... FOR UPDATE locks nothing (there is no row to
    lock) - the real protection is the uq_driver_compliance_items_one_current
    partial unique index at INSERT time, which only two INSERTs actually
    in flight at once can exercise. This forces that overlap
    deterministically (same technique as
    tests/integration/test_owner_operator_enrollment_application.py::
    test_actual_backfill_concurrent_with_number_allocation): the first
    caller's read-then-insert window is held open past the second
    caller's full insert+commit, so the second commits first and the
    first's own INSERT then genuinely collides with it."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock

    import application.compliance.commands as commands_module
    from application.compliance.commands import upsert_compliance_item
    from application.exceptions import ConflictError

    d = _make_driver(qa_db)
    events_before = _compliance_events(qa_db, d.driver_id, "driver.eligibility_changed")
    real_select = commands_module._select_current_for_update
    first_entered = Event()
    entry_lock = Lock()
    release_paused = Event()

    def paused_select(conn, driver_id, item_type):
        row = real_select(conn, driver_id, item_type)
        with entry_lock:
            is_first = not first_entered.is_set()
            first_entered.set()
        if is_first:
            assert release_paused.wait(timeout=10)
        return row

    monkeypatch.setattr(commands_module, "_select_current_for_update", paused_select)

    def attempt(identifier):
        try:
            upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type="MEDICAL_CERT", identifier=identifier)
            return "ok"
        except ConflictError:
            return "conflict"
        finally:
            release_paused.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(attempt, ["A", "B"]))

    assert results == ["conflict", "ok"]
    from application.compliance.queries import list_compliance_items

    items = list_compliance_items(d.driver_id)
    assert len(items) == 1 and items[0].is_current and items[0].supersedes_item_id is None
    assert _compliance_events(qa_db, d.driver_id, "driver.eligibility_changed") == [
        *events_before, {"driver_id": d.driver_id, "eligible": False},
    ]


def test_concurrent_suitability_verify_and_truck_replacement_serialize(qa_db):
    """Two different commands racing on the same current
    driver_vehicle_history row: verify_vehicle_suitability's SELECT ...
    FOR UPDATE and replace_truck's UPDATE ... WHERE ended_at is null
    (application/enrollments/commands.py, certified 10D-2 code, unmodified)
    serialize on the real row lock. Whichever acquires it first
    determines a deterministic, always-clean outcome: either the verify
    commits before the replacement ends the row (both succeed), or the
    replacement ends the row first and the verify's lock-acquiring read
    sees it already superseded and raises ValidationError (never a silent
    double-write, never a raw database error)."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from application.compliance.commands import verify_vehicle_suitability
    from application.compliance.queries import list_compliance_items  # noqa: F401 - keeps import style consistent
    from application.enrollments.commands import replace_truck
    from application.enrollments.queries import get_current_vehicle, list_vehicle_history
    from application.exceptions import ValidationError

    d = _make_driver(qa_db, truck_number="OLD")
    vehicle_history_id = get_current_vehicle(d.enrollment_id).id
    barrier = Barrier(2)

    def do_verify():
        barrier.wait(timeout=10)
        try:
            verify_vehicle_suitability(actor=_manager(), vehicle_history_id=vehicle_history_id,
                                        expected_version=1, decision="Verified")
            return "ok"
        except ValidationError:
            return "rejected"

    def do_replace():
        barrier.wait(timeout=10)
        replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1,
                      truck_number="NEW")
        return "ok"

    with ThreadPoolExecutor(max_workers=2) as pool:
        verify_future = pool.submit(do_verify)
        replace_future = pool.submit(do_replace)
        verify_outcome = verify_future.result(timeout=10)
        replace_outcome = replace_future.result(timeout=10)

    assert replace_outcome == "ok"
    assert verify_outcome in ("ok", "rejected")

    history = {v.id: v for v in list_vehicle_history(d.enrollment_id)}
    old_row = history[vehicle_history_id]
    assert old_row.ended_at is not None
    if verify_outcome == "ok":
        assert old_row.suitability_status == "Verified"
    else:
        assert old_row.suitability_status == "Pending Verification"
    from application.compliance.queries import get_dispatch_eligibility
    result = get_dispatch_eligibility(d.driver_id)
    assert not result.eligible
    assert 'VEHICLE_UNVERIFIED' in {r.code for r in result.blocking_reasons}


def test_alert_sweep_is_idempotent_and_renewal_retriggers_thresholds(qa_db, monkeypatch):
    """Acceptance test 8 - running the sweep twice creates no duplicate
    rows (unique(compliance_item_id, threshold_days)); a renewed item's
    new row (new id) is independently alert-eligible even though the
    prior cycle already triggered all three thresholds."""
    from datetime import date, timedelta

    from application.compliance.commands import run_compliance_alert_sweep, upsert_compliance_item
    from application.compliance.queries import list_compliance_alerts

    d = _make_driver(qa_db)
    expires_soon = (date.today() + timedelta(days=10)).isoformat()
    first = upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type="CDL", expires_on=expires_soon)

    result_1 = run_compliance_alert_sweep()
    assert result_1.alerts_created == 3  # 90, 60, and 30-day thresholds all already reached

    result_2 = run_compliance_alert_sweep()
    assert result_2.alerts_created == 0  # idempotent - nothing new

    alerts_after_first_cycle = list_compliance_alerts(driver_id=d.driver_id, unacknowledged_only=False)
    assert len(alerts_after_first_cycle) == 3
    assert {a.compliance_item_id for a in alerts_after_first_cycle} == {first.item_id}

    renewal = upsert_compliance_item(expected_current_item_id=first.item_id, expected_current_version=1, actor=_manager(), driver_id=d.driver_id, item_type="CDL", expires_on=expires_soon)
    result_3 = run_compliance_alert_sweep()
    assert result_3.alerts_created == 3  # the renewed row's own thresholds, independent of the old item id

    alerts_after_renewal = list_compliance_alerts(driver_id=d.driver_id, unacknowledged_only=False)
    assert len(alerts_after_renewal) == 6
    assert {(a.compliance_item_id, a.item_type, a.is_current) for a in alerts_after_renewal} == {
        (first.item_id, "CDL", False), (renewal.item_id, "CDL", True),
    }
    assert _compliance_events(qa_db, d.driver_id, "driver.compliance_alerts_changed") == [{}, {}]

    from services import realtime_publisher

    announcements = []

    class Publisher:
        def broadcast(self, *, channel, event_type, payload):
            if event_type == "driver.compliance_alerts_changed":
                announcements.append((channel, payload["aggregate_id"], payload["metadata"]))
            return True, ""

    monkeypatch.setattr(realtime_publisher, "get_publisher", lambda: Publisher())
    published = realtime_publisher.process_pending(max_events=500)
    assert sum(r["event_type"] == "driver.compliance_alerts_changed" and r["outcome"] == "published"
               for r in published) == 2
    assert [a for a in announcements if a[0] == "drivers"] == [("drivers", str(d.driver_id), {})] * 2


def _compliance_events(url, driver_id, event_type):
    import db_client

    with db_client.get_engine(url).connect() as conn:
        return list(conn.execute(text(
            "select payload from domain_events where aggregate_type='driver' "
            "and aggregate_id=:id and event_type=:type order by id"
        ), {"id": str(driver_id), "type": event_type}).scalars())


@pytest.mark.parametrize("winner,loser", [
    ("renewal", "renewal"), ("Verified", "renewal"), ("Rejected", "renewal"),
    ("renewal", "Verified"), ("renewal", "Rejected"),
])
def test_renewal_conflicts_with_concurrent_current_change(qa_db, monkeypatch, winner, loser):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event
    from time import monotonic, sleep

    import db_client
    from application.compliance.commands import upsert_compliance_item, verify_compliance_item
    from application.compliance.queries import list_compliance_items
    from application.exceptions import ConflictError

    driver = _make_driver(qa_db)
    common = dict(actor=_manager(), driver_id=driver.driver_id, item_type="CDL")
    first = upsert_compliance_item(**common, expected_current_item_id=None, expected_current_version=None)
    events = _compliance_events(qa_db, driver.driver_id, "driver.eligibility_changed")
    held, release, started = Event(), Event(), Event()
    backend_pids = []
    real_transaction = db_client.transaction

    @contextmanager
    def paused_first_transaction():
        with real_transaction() as conn:
            backend_pids.append(conn.execute(text("select pg_backend_pid()")).scalar_one())
            first_writer = len(backend_pids) == 1
            if not first_writer:
                started.set()
            yield conn
            if first_writer:
                held.set()
                assert release.wait(10)

    monkeypatch.setattr(db_client, "transaction", paused_first_transaction)

    def renew(identifier):
        return upsert_compliance_item(
            **common, expected_current_item_id=first.item_id, expected_current_version=1,
            identifier=identifier,
        )

    def commit_first():
        if winner == "renewal":
            return renew("winning renewal")
        return verify_compliance_item(actor=_manager(), item_id=first.item_id, expected_version=1, decision=winner)

    def stale_decision():
        if loser == "renewal":
            return renew("stale renewal")
        return verify_compliance_item(actor=_manager(), item_id=first.item_id, expected_version=1, decision=loser)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_write = pool.submit(commit_first)
        assert held.wait(10)
        stale_write = pool.submit(stale_decision)
        try:
            assert started.wait(10)
            deadline = monotonic() + 5
            with db_client.get_engine(qa_db).connect() as observer:
                while backend_pids[0] not in observer.execute(
                    text("select pg_blocking_pids(:pid)"), {"pid": backend_pids[1]},
                ).scalar_one():
                    assert monotonic() < deadline, "The competing request never waited on the first DB transaction"
                    sleep(0.02)
        finally:
            release.set()
        first_write.result(timeout=10)
        with pytest.raises(ConflictError):
            stale_write.result(timeout=10)

    history = list_compliance_items(driver.driver_id)
    assert len(_compliance_events(qa_db, driver.driver_id, "driver.eligibility_changed")) == len(events) + 1
    if winner == "renewal":
        current, prior = history
        assert (current.identifier, current.is_current, current.supersedes_item_id) == ("winning renewal", True, first.item_id)
        assert (prior.id, prior.is_current, prior.status, prior.version) == (first.item_id, False, "Pending Verification", 2)
    else:
        assert [(r.id, r.is_current, r.status, r.version) for r in history] == [(first.item_id, True, winner, 2)]


def test_sweep_rolls_back_alerts_when_event_fails(qa_db, monkeypatch):
    from application.compliance import commands
    from application.compliance.queries import list_compliance_alerts

    driver = _make_driver(qa_db)
    commands.upsert_compliance_item(
        actor=_manager(), driver_id=driver.driver_id, item_type="CDL", expires_on="2000-01-01",
        expected_current_item_id=None, expected_current_version=None,
    )
    real_emit = commands.emit_change

    def fail_after_persist(*args):
        real_emit(*args)
        raise RuntimeError("synthetic outbox failure")

    monkeypatch.setattr(commands, "emit_change", fail_after_persist)
    with pytest.raises(RuntimeError, match="synthetic outbox failure"):
        commands.run_compliance_alert_sweep()

    assert list_compliance_alerts(driver_id=driver.driver_id) == []
    assert _compliance_events(qa_db, driver.driver_id, "driver.compliance_alerts_changed") == []



def test_compliance_http_stale_absence_reversal_effective_expiry_and_history(qa_db, monkeypatch):
    import json

    from fastapi.testclient import TestClient
    from api.main import app

    driver = _make_driver(qa_db)
    monkeypatch.delenv("API_AUTH_DEV_MODE", raising=False)
    monkeypatch.setenv("API_AUTH_TOKENS", json.dumps([
        {"token": role, "actor": f"{role}@example.test", "role": role}
        for role in ("manager", "dispatcher")
    ]))
    manager = TestClient(app, headers={"Authorization": "Bearer manager"})
    dispatcher = TestClient(app, headers={"Authorization": "Bearer dispatcher"})
    path = f"/api/v1/drivers/{driver.driver_id}/compliance"
    creation = {"item_type": "CDL", "expires_on": "2000-01-01",
                "expected_current_item_id": None, "expected_current_version": None}
    assert dispatcher.post(path, json=creation).status_code == 403
    response = manager.post(path, json=creation)
    assert response.status_code == 200
    item_id = response.json()["item_id"]
    assert manager.post(path, json=creation).status_code == 409

    decision_path = f"/api/v1/compliance/{item_id}/verify"
    for version, decision in enumerate(("Verified", "Rejected", "Verified"), start=1):
        assert manager.post(decision_path, json={"expected_version": version, "decision": decision}).status_code == 200
    (current,) = manager.get(path).json()
    assert (current["status"], current["effective_status"], current["version"]) == ("Verified", "Expired", 4)
    assert dispatcher.get(path).json() == [{"item_type": "CDL", "eligible": False, "is_current": True}]

    renewal = {**creation, "expected_current_item_id": item_id, "expected_current_version": 4}
    assert manager.post(path, json={**renewal, "expected_current_version": 3}).status_code == 409
    assert manager.post(path, json=renewal).status_code == 200
    assert manager.post(path, json=renewal).status_code == 409
    new, historical = manager.get(path + "/history").json()
    assert (new["supersedes_item_id"], new["status"], new["is_current"]) == (item_id, "Pending Verification", True)
    assert (historical["id"], historical["status"], historical["is_current"]) == (item_id, "Verified", False)
    assert manager.post(decision_path, json={"expected_version": 5, "decision": "Rejected"}).status_code == 422

    suitability_path = f"/api/v1/vehicle-history/{driver.vehicle_history_id}/suitability"
    for version, decision in enumerate(("Verified", "Rejected", "Verified"), start=1):
        response = manager.post(suitability_path, json={"expected_version": version, "decision": decision})
        assert response.status_code == 200
        assert response.json()["new_version"] == version + 1

    monkeypatch.setenv("OWNER_OPERATOR_MAINTENANCE_MODE", "true")
    assert manager.post(path, json=creation).status_code == 400
    assert manager.post(suitability_path, json={"expected_version": 4, "decision": "Rejected"}).status_code == 400
    assert manager.get(path).status_code == 200
