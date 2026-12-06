"""Phase 10D-4 assignment safeguards, exercised against a real disposable
PostgreSQL target. Same qa_db convention as the 10D-2/10D-3 integration
files - a separate file, separate fixture, same pattern."""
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
                "truncate table assignment_rejection_log, driver_assignments, domain_events, "
                "driver_compliance_alerts, driver_compliance_items, driver_vehicle_history, "
                "driver_enrollments, drivers, status_events, loads restart identity cascade"
            )
        )
        conn.execute(text("alter sequence driver_number_seq restart with 1"))
        conn.execute(text("update compliance_item_types set is_mandatory_for_dispatch = false"))
        conn.execute(text("update compliance_requirement_configuration set approved = false"))

    # Owner-operator assignment safeguards are flag-gated, default off -
    # QA exercises them on, matching the plan's "built and tested behind
    # the flag, ahead of 10D-5's production activation" staging.
    monkeypatch.setenv("OWNER_OPERATOR_FEATURES_ENABLED", "true")
    monkeypatch.setenv("OWNER_OPERATOR_ELIGIBILITY_ENFORCED", "true")

    yield url

    db_client._ENGINE_CACHE.pop(url, None)


def _manager():
    from application.auth.models import AuthenticatedActor, Role

    return AuthenticatedActor(actor="manager@calitranscorp.com", role=Role.MANAGER)


def _dispatcher():
    from application.auth.models import AuthenticatedActor, Role

    return AuthenticatedActor(actor="dispatcher@calitranscorp.com", role=Role.DISPATCHER)


def _make_eligible_driver(qa_db, truck_number="OLD"):
    """A driver that passes every eligibility check: current truck
    verified, compliance config explicitly approved with zero mandatory
    item types (a synthetic, QA-only shortcut - not a regulatory
    decision; see application/compliance/commands.py's own docstring on
    why no command anywhere else ever does this)."""
    import db_client
    from application.compliance.commands import verify_vehicle_suitability
    from application.drivers.commands import create_driver

    d = create_driver(actor=_manager(), driver_name="Synthetic Assignment Driver",
                       enrollment_started_at_unknown=True, truck_number=truck_number)
    verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id,
                                expected_version=1, decision="Verified")
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("update compliance_requirement_configuration set approved = true"))
    return d


def _make_load(qa_db, load_id: int, *, status: str = "Ready to Dispatch", booking: str | None = None) -> int:
    import db_client

    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(
            text(
                "insert into loads (id, type, status, port, driver_name, truck_assigned, booking_number) "
                "values (:id, 'Import', :status, 'Bayport', '', '', :booking)"
            ),
            {"id": load_id, "status": status, "booking": booking or f"ASSIGN-{load_id}"},
        )
    return load_id


def test_guarded_dispatch_http_identity_release_and_cancel(qa_db, monkeypatch):
    from fastapi.testclient import TestClient
    from api.main import app
    from application.compliance.commands import verify_vehicle_suitability
    from application.assignments.queries import list_assignments_for_load
    import db_client

    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    d = _make_eligible_driver(qa_db, truck_number="QA-TRUCK")
    _make_load(qa_db, 500)
    client = TestClient(app)
    url = '/api/v1/loads/500/assign-driver'
    base = {'driver': 'Synthetic Assignment Driver', 'truck': 'QA-TRUCK', 'expected_driver': '', 'expected_truck': ''}
    assert client.post(url, json=base).status_code == 422
    assert list_assignments_for_load(500) == []
    window = {'driver_id': d.driver_id, 'planned_starts_at': '2098-01-01T08:00:00Z',
              'planned_ends_at': '2098-01-01T09:00:00Z'}
    assert client.post(url, json={**base, 'driver_id': d.driver_id}).status_code == 422
    assert client.post(url, json={**base, 'planned_starts_at': window['planned_starts_at'],
                                  'planned_ends_at': window['planned_ends_at']}).status_code == 422
    assert client.post(url, json={**base, **window, 'driver': 'Wrong Driver'}).status_code == 422
    assert client.post(url, json={**base, **window, 'truck': 'WRONG'}).status_code == 422
    assert client.post(url, json={**base, **window}).status_code == 200
    a = list_assignments_for_load(500)[0]
    assert client.post(f'/api/v1/assignments/{a.id}/accept', json={'expected_version': 1}).status_code == 200
    verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id, expected_version=2, decision='Rejected')
    assert client.post('/api/v1/loads/500/transition', json={'new_status': 'En Route to Pickup'}).status_code == 422
    assert client.post(f'/api/v1/assignments/{a.id}/cancel', json={'expected_version': 2}).status_code == 200
    with db_client.get_engine(qa_db).connect() as conn:
        load = conn.execute(text('select driver_name, truck_assigned from loads where id=500')).one()
        assert not load.driver_name and not load.truck_assigned


def test_legacy_and_dynamic_writers_cannot_bypass_enabled_dispatch(qa_db):
    import db_client
    from application.auth.models import AuthenticatedActor, Role
    from application.dispatch.commands import apply_legacy_status_update
    from application.loads.commands import update_load_fields
    from application.port_houston.commands import apply_port_houston_extra_columns
    from application.exceptions import ValidationError

    _make_load(qa_db, 510, status="New")
    actor = AuthenticatedActor(actor="manager", role=Role.MANAGER)
    attempts = [
        lambda: db_client.DispatchDatabaseClient().update_row_fields(510, {"Driver Name": "Other", "Truck Assigned": "X"}),
        lambda: db_client.DispatchDatabaseClient().update_row_fields(510, {"Status": "Ready to Dispatch"}),
        lambda: db_client.DispatchDatabaseClient().add_row({"Booking Number": "BYPASS", "Driver Name": "Other"}),
        lambda: apply_legacy_status_update(actor=actor, load_id=510, updates={"Driver Name": "Other"}),
        lambda: update_load_fields(actor=actor, load_id=510, updates={"truck_assigned": "X"}),
        lambda: apply_port_houston_extra_columns(actor=actor, load_id=510, updates={"truck_assigned": "X"}),
    ]
    for attempt in attempts:
        with pytest.raises(ValidationError):
            attempt()
    with db_client.get_engine(qa_db).connect() as conn:
        row = conn.execute(text("select status, driver_name, truck_assigned from loads where id=510")).one()
        assert row.status == "New" and not row.driver_name and not row.truck_assigned
        assert conn.execute(text("select count(*) from loads where booking_number='BYPASS'")).scalar_one() == 0


def test_duplicate_names_resolve_by_driver_id_in_http(qa_db, monkeypatch):
    import db_client
    from api.main import app
    from fastapi.testclient import TestClient
    from application.compliance.commands import verify_vehicle_suitability
    from application.drivers.commands import create_driver

    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    first = _make_eligible_driver(qa_db, truck_number="DUP-A")
    second = create_driver(actor=_manager(), driver_name="Synthetic Assignment Driver", enrollment_started_at_unknown=True, truck_number="DUP-B")
    verify_vehicle_suitability(actor=_manager(), vehicle_history_id=second.vehicle_history_id, expected_version=1, decision="Verified")
    client = TestClient(app)
    _make_load(qa_db, 515)
    mismatched = client.post("/api/v1/loads/515/assign-driver", json={
        "driver": "Synthetic Assignment Driver", "truck": "DUP-A", "driver_id": second.driver_id,
        "planned_starts_at": "2098-01-02T08:00:00Z", "planned_ends_at": "2098-01-02T09:00:00Z"})
    assert mismatched.status_code == 422
    for load_id, driver, truck in [(511, first, "DUP-A"), (512, second, "DUP-B")]:
        _make_load(qa_db, load_id)
        response = client.post(f"/api/v1/loads/{load_id}/assign-driver", json={
            "driver": "Synthetic Assignment Driver", "truck": truck, "driver_id": driver.driver_id,
            "planned_starts_at": "2098-01-02T08:00:00Z", "planned_ends_at": "2098-01-02T09:00:00Z"})
        assert response.status_code == 200, response.text
        with db_client.get_engine(qa_db).connect() as conn:
            row = conn.execute(text("""select e.driver_id, l.driver_name, l.truck_assigned from loads l
                join driver_assignments a on a.load_id=l.id join driver_enrollments e on e.id=a.enrollment_id
                where l.id=:id"""), {"id": load_id}).one()
        assert tuple(row) == (driver.driver_id, "Synthetic Assignment Driver", truck)


@pytest.mark.parametrize("features,enforcement,expected", [
    (False, False, 200), (False, True, 200), (True, False, 200), (True, True, 422),
])
def test_http_feature_flag_combinations(qa_db, monkeypatch, features, enforcement, expected):
    import db_client
    from api.main import app
    from fastapi.testclient import TestClient
    from application.drivers.commands import create_driver

    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    monkeypatch.setenv("OWNER_OPERATOR_FEATURES_ENABLED", str(features).lower())
    monkeypatch.setenv("OWNER_OPERATOR_ELIGIBILITY_ENFORCED", str(enforcement).lower())
    d = create_driver(actor=_manager(), driver_name="Unverified", enrollment_started_at_unknown=True, truck_number="PENDING")
    _make_load(qa_db, 513)
    response = TestClient(app).post("/api/v1/loads/513/assign-driver", json={
        "driver": "Unverified", "truck": "PENDING", "driver_id": d.driver_id,
        "planned_starts_at": "2098-01-02T08:00:00Z", "planned_ends_at": "2098-01-02T09:00:00Z"})
    assert response.status_code == expected, response.text
    with db_client.get_engine(qa_db).connect() as conn:
        count = conn.execute(text("select count(*) from driver_assignments where load_id=513")).scalar_one()
    assert count == int(features and not enforcement)


def test_feature_off_preserves_legacy_http_assignment_shape(qa_db, monkeypatch):
    import db_client
    from api.main import app
    from fastapi.testclient import TestClient
    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    monkeypatch.setenv("OWNER_OPERATOR_FEATURES_ENABLED", "false")
    _make_load(qa_db, 520)
    response = TestClient(app).post("/api/v1/loads/520/assign-driver", json={"driver": "Legacy", "truck": "T1"})
    assert response.status_code == 200, response.text
    with db_client.get_engine(qa_db).connect() as conn:
        row = conn.execute(text("select driver_name, truck_assigned from loads where id=520")).one()
        assert tuple(row) == ("Legacy", "T1")
        assert conn.execute(text("select count(*) from driver_assignments where load_id=520")).scalar_one() == 0


def test_overlap_enforced_when_eligibility_flag_is_off(qa_db, monkeypatch):
    from application.assignments.commands import create_assignment
    from application.drivers.commands import create_driver
    from application.exceptions import ConflictError

    monkeypatch.setenv("OWNER_OPERATOR_ELIGIBILITY_ENFORCED", "false")
    d = create_driver(actor=_manager(), driver_name="Pending", enrollment_started_at_unknown=True, truck_number="PENDING")
    _make_load(qa_db, 516)
    _make_load(qa_db, 517)
    args = dict(actor=_manager(), driver_id=d.driver_id, planned_starts_at="2098-01-02T08:00:00Z",
                planned_ends_at="2098-01-02T09:00:00Z")
    create_assignment(load_id=516, **args)
    with pytest.raises(ConflictError):
        create_assignment(load_id=517, **args)


def test_http_release_skips_only_eligibility_when_flag_off(qa_db, monkeypatch):
    from api.main import app
    from fastapi.testclient import TestClient
    from application.assignments.queries import list_assignments_for_load
    from application.drivers.commands import create_driver

    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    monkeypatch.setenv("OWNER_OPERATOR_ELIGIBILITY_ENFORCED", "false")
    d = create_driver(actor=_manager(), driver_name="Pending", enrollment_started_at_unknown=True, truck_number="PENDING")
    _make_load(qa_db, 521)
    client = TestClient(app)
    body = {"driver": "Pending", "truck": "PENDING", "driver_id": d.driver_id,
            "planned_starts_at": "2098-01-02T08:00:00Z", "planned_ends_at": "2098-01-02T09:00:00Z"}
    assert client.post("/api/v1/loads/521/assign-driver", json=body).status_code == 200
    assert client.post("/api/v1/loads/521/transition", json={"new_status": "En Route to Pickup"}).status_code == 422
    assignment = list_assignments_for_load(521)[0]
    assert client.post(f"/api/v1/assignments/{assignment.id}/accept", json={"expected_version": 1}).status_code == 200
    assert client.post("/api/v1/loads/521/transition", json={"new_status": "En Route to Pickup"}).status_code == 200


def test_reassignment_rechecks_eligibility(qa_db):
    from application.assignments.commands import cancel_assignment, create_assignment
    from application.compliance.commands import verify_vehicle_suitability
    from application.exceptions import ValidationError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 514)
    args = dict(actor=_manager(), driver_id=d.driver_id, load_id=514,
                planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    first = create_assignment(**args)
    cancel_assignment(actor=_manager(), assignment_id=first.assignment_id, expected_version=1)
    verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id, expected_version=2, decision="Rejected")
    with pytest.raises(ValidationError):
        create_assignment(**args)


def test_http_acceptance_rechecks_real_suitability_change(qa_db, monkeypatch):
    from api.main import app
    from fastapi.testclient import TestClient
    from application.assignments.queries import list_assignments_for_load
    from application.compliance.commands import verify_vehicle_suitability

    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 518)
    client = TestClient(app)
    response = client.post("/api/v1/loads/518/assign-driver", json={
        "driver": "Synthetic Assignment Driver", "truck": "OLD", "driver_id": d.driver_id,
        "planned_starts_at": "2098-01-02T08:00:00Z", "planned_ends_at": "2098-01-02T09:00:00Z"})
    assert response.status_code == 200
    assignment = list_assignments_for_load(518)[0]
    verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id, expected_version=2, decision="Rejected")
    response = client.post(f"/api/v1/assignments/{assignment.id}/accept", json={"expected_version": 1})
    assert response.status_code == 422
    assert list_assignments_for_load(518)[0].status == "Proposed"


def test_http_override_cannot_jump_past_release_without_assignment(qa_db, monkeypatch):
    import db_client
    from api.main import app
    from fastapi.testclient import TestClient

    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    _make_load(qa_db, 519, status="New")
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("update loads set driver_name='Legacy', truck_assigned='OLD' where id=519"))
    client = TestClient(app)
    assert client.post("/api/v1/loads/519/assign-driver", json={"driver": "Legacy", "truck": "OLD"}).status_code == 422
    response = client.post("/api/v1/loads/519/transition", json={
        "new_status": "En Route to Delivery", "override": True, "override_reason": "test"})
    assert response.status_code == 422, response.text
    with db_client.get_engine(qa_db).connect() as conn:
        assert conn.execute(text("select status from loads where id=519")).scalar_one() == "New"


def test_maintenance_blocks_driver_and_enrollment_mutations(qa_db, monkeypatch):
    from fastapi.testclient import TestClient
    from api.main import app
    d = _make_eligible_driver(qa_db)
    monkeypatch.setenv('API_AUTH_DEV_MODE', 'true')
    monkeypatch.setenv('OWNER_OPERATOR_MAINTENANCE_MODE', 'true')
    client = TestClient(app)
    assert client.post('/api/v1/drivers', json={'driver_name': 'QA', 'enrollment_started_at_unknown': True}).status_code != 200
    assert client.post(f'/api/v1/enrollments/{d.enrollment_id}/availability',
                       json={'availability': 'Inactive', 'expected_version': 1}).status_code != 200


def test_maintenance_blocks_domain_commands_and_keeps_reads(qa_db, monkeypatch, tmp_path):
    from application.admin import commands as legacy_admin
    from application.assignments import commands as assignments
    from application.compliance import commands as compliance
    from application.drivers import commands as drivers
    from application.drivers.queries import get_driver_detail
    from application.enrollments import commands as enrollments
    from application.exceptions import CommandFailedError, AuthorizationError
    from application.auth.models import AuthenticatedActor, Role
    from scripts.backfill_owner_operator_enrollments import run
    from workers.compliance_handlers import handle_compliance_check_expirations
    from pages_app.admin import _upsert_driver
    from db_client import DispatchDatabaseClient

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 506)
    a = assignments.create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=506,
        planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    monkeypatch.setenv("OWNER_OPERATOR_MAINTENANCE_MODE", "true")
    operations = [
        lambda: drivers.create_driver(actor=_manager(), driver_name="x", enrollment_started_at_unknown=True),
        lambda: drivers.update_driver_profile(actor=_manager(), driver_id=d.driver_id, expected_updated_at="x"),
        lambda: drivers.update_driver_contact(actor=_manager(), driver_id=d.driver_id, expected_updated_at="x"),
        lambda: legacy_admin.create_driver(actor=_manager(), driver_name="x"),
        lambda: _upsert_driver({}),
        lambda: DispatchDatabaseClient().update_row_fields(506, {"Driver Name": "bypass"}),
        lambda: enrollments.create_enrollment(actor=_manager(), driver_id=d.driver_id, started_at_unknown=True),
        lambda: enrollments.end_enrollment(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, ended_at_unknown=True),
        lambda: enrollments.set_driver_availability(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, availability="Inactive"),
        lambda: enrollments.replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1),
        lambda: compliance.upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type="x"),
        lambda: compliance.verify_compliance_item(actor=_manager(), item_id=1, expected_version=1, decision="Verified"),
        lambda: compliance.verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id, expected_version=2, decision="Rejected"),
        lambda: compliance.set_item_type_mandatory(actor=_manager(), item_type="x", expected_is_mandatory=False, is_mandatory=True),
        lambda: compliance.run_compliance_alert_sweep(),
        lambda: assignments.create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=506, planned_starts_at="x", planned_ends_at="y"),
        lambda: assignments.accept_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=1),
        lambda: assignments.decline_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=1, decline_reason="x"),
        lambda: assignments.cancel_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=1),
        lambda: assignments.release_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=1),
        lambda: run(tmp_path / "not-read.csv", qa_db),
    ]
    for operation in operations:
        with pytest.raises(CommandFailedError, match="maintenance"):
            operation()
    assert get_driver_detail(d.driver_id) is not None
    assert handle_compliance_check_expirations({})[0] is False
    with pytest.raises(AuthorizationError):
        drivers.create_driver(actor=AuthenticatedActor(actor="accounting", role=Role.ACCOUNTING),
                              driver_name="x", enrollment_started_at_unknown=True)


@pytest.mark.parametrize("features,eligibility", [("false", "false"), ("false", "true"), ("true", "false"), ("true", "true")])
def test_maintenance_is_independent_of_other_flags(qa_db, monkeypatch, features, eligibility):
    from application.drivers.commands import create_driver
    from application.exceptions import CommandFailedError
    from db_client import DispatchDatabaseClient
    monkeypatch.setenv("OWNER_OPERATOR_FEATURES_ENABLED", features)
    monkeypatch.setenv("OWNER_OPERATOR_ELIGIBILITY_ENFORCED", eligibility)
    monkeypatch.setenv("OWNER_OPERATOR_MAINTENANCE_MODE", "true")
    with pytest.raises(CommandFailedError, match="maintenance"):
        create_driver(actor=_manager(), driver_name="x", enrollment_started_at_unknown=True)
    with pytest.raises(CommandFailedError, match="maintenance"):
        DispatchDatabaseClient().update_row_fields(123, {"truck_assigned": "bypass"})


def test_assignment_event_reaches_configured_publisher_channel(qa_db, monkeypatch):
    import db_client
    from application.assignments.commands import create_assignment
    from services import realtime_publisher

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 501)
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text('delete from domain_events'))
    sent = []
    class Publisher:
        def broadcast(self, *, channel, event_type, payload):
            sent.append((channel, event_type, payload))
            return True, ''
    monkeypatch.setattr(realtime_publisher, 'get_publisher', lambda: Publisher())
    create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=501,
                      planned_starts_at='2098-01-02T08:00:00Z', planned_ends_at='2098-01-02T09:00:00Z')
    outcome = realtime_publisher.process_one()
    assert outcome['outcome'] == 'published'
    assert sent[0][0:2] == ('loads', 'assignment.status_changed')
    assert sent[0][2]['metadata']['load_id'] == 501


def test_eligibility_events_are_transactional_and_retried(qa_db, monkeypatch):
    import json
    import db_client
    from application.enrollments.commands import set_driver_availability
    from services import realtime_publisher

    d = _make_eligible_driver(qa_db)
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("delete from domain_events"))
    set_driver_availability(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, availability="Inactive")
    with db_client.get_engine(qa_db).connect() as conn:
        rows = conn.execute(text("select event_type, payload from domain_events order by id")).all()
    payloads = {r.event_type: (r.payload if isinstance(r.payload, dict) else json.loads(r.payload)) for r in rows}
    assert payloads["driver.availability_changed"] == {"driver_id": d.driver_id, "status": "Inactive"}
    assert payloads["driver.eligibility_changed"] == {"driver_id": d.driver_id, "eligible": False}

    sent = []
    class Publisher:
        def broadcast(self, *, channel, event_type, payload):
            sent.append((channel, event_type, payload))
            return (len(sent) > 1, "temporary" if len(sent) == 1 else "")
    monkeypatch.setattr(realtime_publisher, "get_publisher", lambda: Publisher())
    assert realtime_publisher.process_one()["outcome"] == "retrying"
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("update domain_events set available_at=now() where status='pending'"))
    assert realtime_publisher.process_one()["outcome"] == "published"
    assert sent[0][0] == sent[1][0] == "drivers"
    assert realtime_publisher.process_one()["outcome"] == "published"
    assert sent[2][0:2] == ("drivers", "driver.eligibility_changed")
    assert sent[2][2]["metadata"] == {"driver_id": d.driver_id, "eligible": False}

    before = len(rows)
    monkeypatch.setattr("application.enrollments.commands.emit_change", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("event failure")))
    with pytest.raises(RuntimeError, match="event failure"):
        set_driver_availability(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=2, availability="Active")
    with db_client.get_engine(qa_db).connect() as conn:
        assert conn.execute(text("select availability from driver_enrollments where id=:id"), {"id": d.enrollment_id}).scalar_one() == "Inactive"
        assert conn.execute(text("select count(*) from domain_events")).scalar_one() == before


def test_global_requirement_change_emits_per_driver_boolean_events(qa_db):
    import json
    import db_client
    from application.compliance.commands import set_item_type_mandatory

    d = _make_eligible_driver(qa_db)
    with db_client.get_engine(qa_db).begin() as conn:
        item = conn.execute(text("select item_type from compliance_item_types order by item_type limit 1")).scalar_one()
        conn.execute(text("delete from domain_events"))
    set_item_type_mandatory(actor=_manager(), item_type=item, expected_is_mandatory=False, is_mandatory=True)
    with db_client.get_engine(qa_db).connect() as conn:
        rows = conn.execute(text("select aggregate_id, payload from domain_events where event_type='driver.eligibility_changed'")).all()
    assert len(rows) == 1 and rows[0].aggregate_id == str(d.driver_id)
    payload = rows[0].payload if isinstance(rows[0].payload, dict) else json.loads(rows[0].payload)
    assert payload == {"driver_id": d.driver_id, "eligible": False}


def test_eligibility_event_can_report_approved_eligible_state(qa_db):
    import json
    import db_client
    from application.enrollments.commands import set_driver_availability

    d = _make_eligible_driver(qa_db)
    set_driver_availability(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, availability="Active")
    with db_client.get_engine(qa_db).connect() as conn:
        payload = conn.execute(text("select payload from domain_events where event_type='driver.eligibility_changed' order by id desc limit 1")).scalar_one()
    if not isinstance(payload, dict):
        payload = json.loads(payload)
    assert payload == {"driver_id": d.driver_id, "eligible": True}


def test_all_owner_operator_events_reach_resolved_channels(qa_db, monkeypatch):
    from application.assignments.commands import create_assignment, accept_assignment
    from application.enrollments.commands import set_driver_availability
    from services import realtime_publisher

    d = _make_eligible_driver(qa_db)
    set_driver_availability(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, availability="Active")
    _make_load(qa_db, 508)
    a = create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=508,
                          planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    accept_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=1)
    sent = []
    class Publisher:
        def broadcast(self, *, channel, event_type, payload):
            sent.append((channel, event_type, payload["metadata"]))
            return True, ""
    monkeypatch.setattr(realtime_publisher, "get_publisher", lambda: Publisher())
    assert all(result["outcome"] == "published" for result in realtime_publisher.process_pending())
    channels = {(channel, event_type) for channel, event_type, _ in sent}
    assert {("enrollments", "enrollment.status_changed"), ("drivers", "driver.availability_changed"),
            ("drivers", "driver.eligibility_changed"), ("loads", "assignment.status_changed")} <= channels
    for channel, event_type, payload in sent:
        if event_type == "driver.eligibility_changed":
            assert set(payload) == {"driver_id", "eligible"} and isinstance(payload["eligible"], bool)


def test_assignment_lifecycle_emits_each_committed_transition(qa_db):
    import json
    import db_client
    from application.assignments.commands import create_assignment, accept_assignment, decline_assignment, cancel_assignment, release_assignment
    from application.loads.commands import transition_load

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 509, status="At Delivery")
    def propose():
        return create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=509,
                                 planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    a = propose()
    decline_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=1, decline_reason="x")
    b = propose()
    cancel_assignment(actor=_manager(), assignment_id=b.assignment_id, expected_version=1)
    c = propose()
    accept_assignment(actor=_manager(), assignment_id=c.assignment_id, expected_version=1)
    transition_load(509, "Completed", actor=_manager())
    release_assignment(actor=_manager(), assignment_id=c.assignment_id, expected_version=3)
    with db_client.get_engine(qa_db).connect() as conn:
        values = conn.execute(text("select payload from domain_events where event_type='assignment.status_changed' order by id")).scalars().all()
    payloads = [v if isinstance(v, dict) else json.loads(v) for v in values]
    assert [p["status"] for p in payloads] == ["Proposed", "Declined", "Proposed", "Cancelled", "Proposed", "Accepted", "Completed", "Released"]
    assert all(set(p) == {"assignment_id", "load_id", "enrollment_id", "status"} for p in payloads)


def test_maintenance_http_permissions_and_reads(qa_db, monkeypatch):
    from fastapi.testclient import TestClient
    from api.auth import require_auth
    from api.main import app
    from application.auth.models import AuthenticatedActor, Role

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 507)
    monkeypatch.setenv("OWNER_OPERATOR_MAINTENANCE_MODE", "true")
    client = TestClient(app)
    try:
        app.dependency_overrides[require_auth] = lambda: _manager()
        assert client.get(f"/api/v1/drivers/{d.driver_id}/enrollments").status_code == 200
        url = f"/api/v1/enrollments/{d.enrollment_id}/availability"
        payload = {"availability": "Inactive", "expected_version": 1}
        assert client.post(url, json=payload).status_code == 400
        assert client.post("/api/v1/loads/507/assign-driver", json={
            "driver": "Synthetic Assignment Driver", "truck": "OLD", "driver_id": d.driver_id,
            "planned_starts_at": "2098-01-02T08:00:00Z", "planned_ends_at": "2098-01-02T09:00:00Z",
        }).status_code == 400
        app.dependency_overrides[require_auth] = lambda: AuthenticatedActor(actor="accounting", role=Role.ACCOUNTING)
        assert client.post(url, json=payload).status_code == 403
    finally:
        app.dependency_overrides.pop(require_auth, None)


def test_standalone_assignment_projection_decline_and_reassignment(qa_db):
    import db_client
    from application.assignments.commands import create_assignment, decline_assignment
    from application.assignments.queries import list_assignments_for_load

    d = _make_eligible_driver(qa_db, truck_number="PROJECTION")
    _make_load(qa_db, 502)
    window = dict(planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    proposed = create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=502, **window)
    with db_client.get_engine(qa_db).connect() as conn:
        assert tuple(conn.execute(text("select driver_name, truck_assigned from loads where id=502")).one()) == (
            "Synthetic Assignment Driver", "PROJECTION")
    decline_assignment(actor=_manager(), assignment_id=proposed.assignment_id, expected_version=1, decline_reason="unavailable")
    with db_client.get_engine(qa_db).connect() as conn:
        assert not any(conn.execute(text("select driver_name, truck_assigned from loads where id=502")).one())
    new = create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=502, **window)
    rows = list_assignments_for_load(502)
    assert new.assignment_id != proposed.assignment_id
    assert {row.status for row in rows} == {"Declined", "Proposed"}


def test_concurrent_same_load_assignments_one_wins_and_projection_matches(qa_db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    import db_client
    from application.assignments.commands import create_assignment
    from application.drivers.commands import create_driver
    from application.exceptions import ConflictError

    a = _make_eligible_driver(qa_db, truck_number="TRUCK-A")
    b = create_driver(actor=_manager(), driver_name="Second synthetic driver", enrollment_started_at_unknown=True, truck_number="TRUCK-B")
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("update driver_vehicle_history set suitability_status='Verified' where enrollment_id=:id"), {"id": b.enrollment_id})
    _make_load(qa_db, 503)
    barrier = Barrier(2)
    def attempt(driver_id):
        barrier.wait(timeout=10)
        try:
            create_assignment(actor=_manager(), driver_id=driver_id, load_id=503,
                              planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
            return "ok"
        except ConflictError:
            return "conflict"
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, [a.driver_id, b.driver_id])) == ["conflict", "ok"]
    with db_client.get_engine(qa_db).connect() as conn:
        row = conn.execute(text("""select l.driver_name, l.truck_assigned, d.driver_name, v.truck_number
            from loads l join driver_assignments a on a.load_id=l.id and a.status='Proposed'
            join driver_enrollments e on e.id=a.enrollment_id join drivers d on d.id=e.driver_id
            join driver_vehicle_history v on v.enrollment_id=e.id and v.ended_at is null and not v.ended_at_unknown
            where l.id=503""")).one()
        assert row[0:2] == row[2:4]


def test_replacement_requires_new_proposal_before_release(qa_db):
    from application.assignments.commands import accept_assignment, create_assignment
    from application.compliance.commands import verify_vehicle_suitability
    from application.enrollments.commands import replace_truck
    from application.exceptions import ValidationError
    from application.loads.commands import transition_load

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 504)
    a = create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=504,
                          planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    accept_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=1)
    replacement = replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1, truck_number="NEW")
    verify_vehicle_suitability(actor=_manager(), vehicle_history_id=replacement.new_vehicle_history_id,
                               expected_version=1, decision="Verified")
    with pytest.raises(ValidationError):
        transition_load(504, "En Route to Pickup", actor=_manager())


def test_cancel_load_requires_resolving_outstanding_assignment(qa_db):
    from application.assignments.commands import cancel_assignment, create_assignment
    from application.exceptions import ValidationError
    from application.loads.commands import cancel_load

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 505)
    a = create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=505,
                          planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    with pytest.raises(ValidationError):
        cancel_load(actor=_manager(), load_id=505)
    cancel_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=1)
    assert cancel_load(actor=_manager(), load_id=505).ok


def test_create_assignment_requires_explicit_window_no_all_day_default(qa_db):
    from application.assignments.commands import create_assignment
    from application.exceptions import ValidationError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 1)

    with pytest.raises(ValidationError):
        create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=1, planned_starts_at=None, planned_ends_at=None)


def test_create_assignment_blocks_on_ineligible_driver_no_row_written(qa_db):
    from application.assignments.commands import create_assignment
    from application.assignments.queries import list_assignments_for_load
    from application.drivers.commands import create_driver
    from application.exceptions import ValidationError

    ineligible = create_driver(actor=_manager(), driver_name="Synthetic Ineligible", enrollment_started_at_unknown=True)
    _make_load(qa_db, 2)

    with pytest.raises(ValidationError):
        create_assignment(actor=_manager(), driver_id=ineligible.driver_id, load_id=2,
                           planned_starts_at="2026-01-01T08:00:00+00:00", planned_ends_at="2026-01-01T12:00:00+00:00")

    assert list_assignments_for_load(2) == []


def test_overlap_rejected_and_rejection_log_survives_rollback(qa_db):
    from application.assignments.commands import create_assignment
    from application.assignments.queries import list_assignments_for_load
    from application.exceptions import ConflictError
    from sqlalchemy import text as sa_text
    import db_client

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 3)
    _make_load(qa_db, 4)

    create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=3,
                       planned_starts_at="2026-01-01T08:00:00+00:00", planned_ends_at="2026-01-01T12:00:00+00:00")

    with pytest.raises(ConflictError):
        create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=4,
                           planned_starts_at="2026-01-01T10:00:00+00:00", planned_ends_at="2026-01-01T14:00:00+00:00")

    assert list_assignments_for_load(4) == []
    with db_client.get_engine(qa_db).connect() as conn:
        rejections = conn.execute(sa_text("select reason from assignment_rejection_log where attempted_load_id = 4")).fetchall()
    assert len(rejections) == 1
    assert "Overlapping" in rejections[0].reason


def test_one_outstanding_assignment_per_load(qa_db):
    import db_client
    from application.assignments.commands import create_assignment
    from application.drivers.commands import create_driver
    from application.exceptions import ConflictError

    d1 = _make_eligible_driver(qa_db, truck_number="A")
    d2 = create_driver(actor=_manager(), driver_name="Synthetic Second Driver", enrollment_started_at_unknown=True, truck_number="B")
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("""
            update driver_vehicle_history set suitability_status='Verified'
            where enrollment_id = :id
        """), {"id": d2.enrollment_id})
    _make_load(qa_db, 5)

    create_assignment(actor=_manager(), driver_id=d1.driver_id, load_id=5,
                       planned_starts_at="2026-02-01T08:00:00+00:00", planned_ends_at="2026-02-01T12:00:00+00:00")

    with pytest.raises(ConflictError):
        create_assignment(actor=_manager(), driver_id=d2.driver_id, load_id=5,
                           planned_starts_at="2026-03-01T08:00:00+00:00", planned_ends_at="2026-03-01T12:00:00+00:00")


def test_non_overlapping_same_day_assignments_both_succeed(qa_db):
    from application.assignments.commands import create_assignment

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 6)
    _make_load(qa_db, 7)

    create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=6,
                       planned_starts_at="2026-01-05T08:00:00+00:00", planned_ends_at="2026-01-05T11:00:00+00:00")
    create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=7,
                       planned_starts_at="2026-01-05T13:00:00+00:00", planned_ends_at="2026-01-05T16:00:00+00:00")


def test_transition_matrix_accept_decline_cancel_duplicate_idempotent(qa_db):
    from application.assignments.commands import accept_assignment, cancel_assignment, create_assignment, decline_assignment
    from application.exceptions import ConflictError, ValidationError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 8)
    result = create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=8,
                                planned_starts_at="2026-01-10T08:00:00+00:00", planned_ends_at="2026-01-10T12:00:00+00:00")

    # Stale version on an otherwise-valid transition: ConflictError, not ValidationError.
    with pytest.raises(ConflictError):
        decline_assignment(actor=_manager(), assignment_id=result.assignment_id, expected_version=99, decline_reason="x")

    accepted = accept_assignment(actor=_manager(), assignment_id=result.assignment_id, expected_version=1)
    assert accepted.status == "Accepted" and accepted.changed is True

    # Duplicate accept on an already-Accepted row: idempotent, no error, no state change.
    duplicate = accept_assignment(actor=_manager(), assignment_id=result.assignment_id, expected_version=99)
    assert duplicate.status == "Accepted" and duplicate.changed is False and duplicate.version == accepted.version

    # Accepted -> Declined is disabled (BUSINESS_REQUIREMENTS.md Sec5.6 still [OPEN]).
    with pytest.raises(ValidationError):
        decline_assignment(actor=_manager(), assignment_id=result.assignment_id, expected_version=accepted.version, decline_reason="x")

    cancelled = cancel_assignment(actor=_manager(), assignment_id=result.assignment_id, expected_version=accepted.version)
    assert cancelled.status == "Cancelled"

    # Duplicate cancel on an already-Cancelled row with the now-current version: idempotent, no error.
    duplicate_cancel = cancel_assignment(actor=_manager(), assignment_id=result.assignment_id, expected_version=cancelled.version)
    assert duplicate_cancel.status == "Cancelled" and duplicate_cancel.changed is False

    # A genuinely invalid transition shape (Cancelled is terminal) with a stale version still reports the
    # terminal-state mismatch, not a version conflict - status is checked before version throughout.
    with pytest.raises(ValidationError):
        decline_assignment(actor=_manager(), assignment_id=result.assignment_id, expected_version=1, decline_reason="x")


def test_full_assignment_command_matrix_and_stale_versions(qa_db):
    import db_client
    from application.assignments import commands
    from application.exceptions import ConflictError, ValidationError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 522)
    a = commands.create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=522,
        planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    actions = {
        "Accepted": lambda v: commands.accept_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=v),
        "Declined": lambda v: commands.decline_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=v, decline_reason="no"),
        "Cancelled": lambda v: commands.cancel_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=v),
        "Released": lambda v: commands.release_assignment(actor=_manager(), assignment_id=a.assignment_id, expected_version=v),
    }
    allowed = {"Proposed": {"Accepted", "Declined", "Cancelled"}, "Accepted": {"Cancelled"},
               "Declined": set(), "Cancelled": set(), "Completed": {"Released"}, "Released": set()}
    for source, targets in allowed.items():
        for target, action in actions.items():
            with db_client.get_engine(qa_db).begin() as conn:
                conn.execute(text("update driver_assignments set status=:status, version=7 where id=:id"), {"status": source, "id": a.assignment_id})
                conn.execute(text("update loads set driver_name='Synthetic Assignment Driver', truck_assigned='OLD' where id=522"))
                before = conn.execute(text("select count(*) from domain_events")).scalar_one()
            if target in targets:
                with pytest.raises(ConflictError):
                    action(6)
                assert action(7).changed
            elif target == source:
                result = action(6)
                assert not result.changed and result.version == 7
            else:
                with pytest.raises(ValidationError):
                    action(7)
                with db_client.get_engine(qa_db).connect() as conn:
                    row = conn.execute(text("select status, version from driver_assignments where id=:id"), {"id": a.assignment_id}).one()
                    assert tuple(row) == (source, 7)
                    assert conn.execute(text("select count(*) from domain_events")).scalar_one() == before


def test_system_completion_matrix(qa_db):
    import db_client
    from application.assignments.commands import complete_assignment_for_load, create_assignment
    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 528)
    a = create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=528,
        planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    for status in ("Proposed", "Accepted", "Declined", "Cancelled", "Completed", "Released"):
        with db_client.get_engine(qa_db).begin() as conn:
            conn.execute(text("update driver_assignments set status=:status, version=7 where id=:id"), {"status": status, "id": a.assignment_id})
            result = complete_assignment_for_load(conn=conn, load_id=528, actor_display_name="test")
            row = conn.execute(text("select status, version from driver_assignments where id=:id"), {"id": a.assignment_id}).one()
        if status == "Accepted":
            assert result == a.assignment_id and tuple(row) == ("Completed", 8)
        elif status == "Proposed":
            assert result == a.assignment_id and tuple(row) == (status, 7)
        else:
            assert result is None and tuple(row) == (status, 7)


def test_failed_reassignment_keeps_existing_assignment_projection_and_events(qa_db):
    import db_client
    from application.assignments.commands import create_assignment
    from application.exceptions import ConflictError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 523)
    args = dict(actor=_manager(), driver_id=d.driver_id, load_id=523,
                planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    old = create_assignment(**args)
    with db_client.get_engine(qa_db).connect() as conn:
        before = conn.execute(text("select driver_name, truck_assigned from loads where id=523")).one()
        event_count = conn.execute(text("select count(*) from domain_events")).scalar_one()
    with pytest.raises(ConflictError):
        create_assignment(**args)
    with db_client.get_engine(qa_db).connect() as conn:
        assert conn.execute(text("select driver_name, truck_assigned from loads where id=523")).one() == before
        assert conn.execute(text("select status from driver_assignments where id=:id"), {"id": old.assignment_id}).scalar_one() == "Proposed"
        assert conn.execute(text("select count(*) from domain_events")).scalar_one() == event_count
        assert conn.execute(text("select count(*) from assignment_rejection_log where attempted_load_id=523")).scalar_one() == 1


@pytest.mark.parametrize("failed_event", ["assignment", "load"])
def test_assignment_event_failure_rolls_back_projection_and_assignment(qa_db, monkeypatch, failed_event):
    import db_client
    from application.assignments import commands
    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 527)
    with db_client.get_engine(qa_db).connect() as conn:
        before = conn.execute(text("select count(*) from domain_events")).scalar_one()
    def fail_event(*args, **kwargs):
        raise RuntimeError("synthetic event failure")
    if failed_event == "assignment":
        monkeypatch.setattr(commands, "_emit_assignment_status_changed", fail_event)
    else:
        monkeypatch.setattr("services.dispatch_transition_service._emit_load_assignment_changed_event", fail_event)
    with pytest.raises(RuntimeError, match="synthetic event failure"):
        commands.create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=527,
            planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    with db_client.get_engine(qa_db).connect() as conn:
        assert conn.execute(text("select count(*) from driver_assignments where load_id=527")).scalar_one() == 0
        row = conn.execute(text("select driver_name, truck_assigned from loads where id=527")).one()
        assert not row.driver_name and not row.truck_assigned
        assert conn.execute(text("select count(*) from domain_events")).scalar_one() == before


def test_dispatcher_can_create_assignment_accounting_cannot(qa_db):
    """DISPATCH_TRANSITION (plan Sec2.7) is deliberately granted to
    dispatcher for create_assignment specifically - a dispatcher proposing
    a driver is normal day-to-day dispatch work, not a management-only
    action. Accounting has no DISPATCH_TRANSITION at all."""
    from application.auth.models import AuthenticatedActor, Role
    from application.assignments.commands import create_assignment
    from application.exceptions import AuthorizationError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 9)
    _make_load(qa_db, 90)

    create_assignment(actor=_dispatcher(), driver_id=d.driver_id, load_id=9,
                       planned_starts_at="2026-01-01T08:00:00+00:00", planned_ends_at="2026-01-01T12:00:00+00:00")

    accounting = AuthenticatedActor(actor="accounting@calitranscorp.com", role=Role.ACCOUNTING)
    with pytest.raises(AuthorizationError):
        create_assignment(actor=accounting, driver_id=d.driver_id, load_id=90,
                           planned_starts_at="2026-04-01T08:00:00+00:00", planned_ends_at="2026-04-01T12:00:00+00:00")


def test_enrollment_termination_blocked_while_assignment_outstanding(qa_db):
    from application.assignments.commands import cancel_assignment, create_assignment
    from application.enrollments.commands import end_enrollment
    from application.exceptions import ValidationError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 10)
    result = create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=10,
                                planned_starts_at="2026-01-15T08:00:00+00:00", planned_ends_at="2026-01-15T12:00:00+00:00")

    with pytest.raises(ValidationError, match="10"):
        end_enrollment(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, ended_at_unknown=True)

    cancel_assignment(actor=_manager(), assignment_id=result.assignment_id, expected_version=1)
    end_enrollment(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, ended_at_unknown=True)


def test_eligibility_rechecked_at_acceptance_not_only_proposal(qa_db):
    import db_client
    from application.assignments.commands import accept_assignment, create_assignment
    from application.exceptions import ValidationError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 11)
    result = create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=11,
                                planned_starts_at="2026-01-20T08:00:00+00:00", planned_ends_at="2026-01-20T12:00:00+00:00")

    # Driver becomes ineligible between proposal and acceptance (truck rejected).
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text(
            "update driver_vehicle_history set suitability_status = 'Rejected' "
            "where enrollment_id = :id and ended_at is null and not ended_at_unknown"
        ), {"id": d.enrollment_id})

    with pytest.raises(ValidationError):
        accept_assignment(actor=_manager(), assignment_id=result.assignment_id, expected_version=1)


def test_concurrent_overlapping_create_assignment_one_wins_one_conflicts(qa_db):
    """Real two-connection concurrency test: two genuinely concurrent
    create_assignment calls for the SAME enrollment with overlapping
    windows against DIFFERENT loads - the EXCLUDE constraint must let
    exactly one commit, serialized by the enrollment row lock (resource
    1) both calls acquire first."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from application.assignments.commands import create_assignment
    from application.exceptions import ConflictError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 12)
    _make_load(qa_db, 13)
    barrier = Barrier(2)

    def attempt(load_id):
        barrier.wait(timeout=10)
        try:
            create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=load_id,
                               planned_starts_at="2026-02-10T08:00:00+00:00", planned_ends_at="2026-02-10T12:00:00+00:00")
            return "ok"
        except ConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(attempt, [12, 13]))

    assert results == ["conflict", "ok"]


@pytest.mark.parametrize("other", ["termination", "replacement", "availability", "compliance", "mandatory", "suitability", "renewal"])
def test_assignment_serializes_with_enrollment_and_compliance_mutations(qa_db, monkeypatch, other):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import db_client
    from application.assignments import commands as assignment_commands
    from application.compliance import commands as compliance_commands
    from application.compliance.queries import get_dispatch_eligibility
    from application.enrollments import commands as enrollment_commands
    from application.exceptions import ValidationError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 524)
    with db_client.get_engine(qa_db).connect() as conn:
        item_type = conn.execute(text("select item_type from compliance_item_types order by item_type limit 1")).scalar_one()
    item = compliance_commands.upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type=item_type)
    held, release, started, finished = Event(), Event(), Event(), Event()
    real_check = assignment_commands.get_dispatch_eligibility
    def pause_after_check(driver_id, *, conn):
        result = real_check(driver_id, conn=conn)
        held.set()
        assert release.wait(10)
        return result
    monkeypatch.setattr(assignment_commands, "get_dispatch_eligibility", pause_after_check)
    def propose():
        return assignment_commands.create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=524,
            planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    def mutate():
        try:
            started.set()
            if other == "termination":
                try:
                    enrollment_commands.end_enrollment(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, ended_at_unknown=True)
                except ValidationError:
                    return "blocked"
            elif other == "replacement":
                enrollment_commands.replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1, truck_number="NEW")
            elif other == "availability":
                enrollment_commands.set_driver_availability(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, availability="Inactive")
            elif other == "compliance":
                compliance_commands.verify_compliance_item(actor=_manager(), item_id=item.item_id, expected_version=1, decision="Rejected")
            elif other == "suitability":
                compliance_commands.verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id, expected_version=2, decision="Rejected")
            elif other == "renewal":
                compliance_commands.upsert_compliance_item(expected_current_item_id=item.item_id, expected_current_version=1, actor=_manager(), driver_id=d.driver_id, item_type=item_type)
            else:
                compliance_commands.set_item_type_mandatory(actor=_manager(), item_type=item_type, expected_is_mandatory=False, is_mandatory=True)
            return "committed"
        finally:
            finished.set()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(propose)
        assert held.wait(10)
        second = pool.submit(mutate)
        try:
            assert started.wait(10)
            assert not finished.wait(0.25), f"{other} did not block on assignment's real locks"
        finally:
            release.set()
        assert first.result(timeout=10).status == "Proposed"
        assert second.result(timeout=10) == ("blocked" if other == "termination" else "committed")
    if other in {"replacement", "availability", "mandatory", "suitability"}:
        assert not get_dispatch_eligibility(d.driver_id).eligible


@pytest.mark.parametrize("other", ["termination", "replacement", "availability", "compliance", "mandatory", "suitability", "renewal"])
def test_assignment_rechecks_after_concurrent_mutation_commits(qa_db, monkeypatch, other):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event, get_ident
    import db_client
    from application.assignments.commands import create_assignment
    from application.compliance import commands as compliance
    from application.enrollments import commands as enrollment
    from application.exceptions import NotFoundError, ValidationError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 525)
    with db_client.get_engine(qa_db).connect() as conn:
        item_type = conn.execute(text("select item_type from compliance_item_types order by item_type limit 1")).scalar_one()
    item = compliance.upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type=item_type)
    compliance.verify_compliance_item(actor=_manager(), item_id=item.item_id, expected_version=1, decision="Verified")
    if other in {"compliance", "renewal"}:
        with db_client.get_engine(qa_db).begin() as conn:
            conn.execute(text("update compliance_item_types set is_mandatory_for_dispatch=true where item_type=:item"), {"item": item_type})
            conn.execute(text("update compliance_requirement_configuration set approved=true"))
    held, release, started, finished = Event(), Event(), Event(), Event()
    mutator = {"id": None}
    real_transaction = db_client.transaction
    @contextmanager
    def paused_transaction(*args, **kwargs):
        with real_transaction(*args, **kwargs) as conn:
            yield conn
            if get_ident() == mutator["id"]:
                held.set()
                assert release.wait(10)
    monkeypatch.setattr(db_client, "transaction", paused_transaction)
    def mutate():
        mutator["id"] = get_ident()
        if other == "termination":
            return enrollment.end_enrollment(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, ended_at_unknown=True)
        if other == "replacement":
            return enrollment.replace_truck(actor=_manager(), enrollment_id=d.enrollment_id, expected_enrollment_version=1, truck_number="NEW")
        if other == "availability":
            return enrollment.set_driver_availability(actor=_manager(), enrollment_id=d.enrollment_id, expected_version=1, availability="Inactive")
        if other == "compliance":
            return compliance.verify_compliance_item(actor=_manager(), item_id=item.item_id, expected_version=2, decision="Rejected")
        if other == "suitability":
            return compliance.verify_vehicle_suitability(actor=_manager(), vehicle_history_id=d.vehicle_history_id, expected_version=2, decision="Rejected")
        if other == "renewal":
            return compliance.upsert_compliance_item(expected_current_item_id=item.item_id, expected_current_version=2, actor=_manager(), driver_id=d.driver_id, item_type=item_type)
        return compliance.set_item_type_mandatory(actor=_manager(), item_type=item_type, expected_is_mandatory=False, is_mandatory=True)
    def propose():
        started.set()
        try:
            create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=525,
                planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
        except (NotFoundError, ValidationError):
            return "rejected"
        finally:
            finished.set()
        return "unexpectedly assigned"
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(mutate)
        assert held.wait(10)
        second = pool.submit(propose)
        try:
            assert started.wait(10)
            assert not finished.wait(0.25), f"proposal did not wait for {other}"
        finally:
            release.set()
        first.result(timeout=10)
        assert second.result(timeout=10) == "rejected"


def test_concurrent_accept_and_cancel_obey_versions_and_projection(qa_db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    import db_client
    from application.assignments.commands import accept_assignment, cancel_assignment, create_assignment
    from application.exceptions import ConflictError, ValidationError

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 526)
    a = create_assignment(actor=_manager(), driver_id=d.driver_id, load_id=526,
                          planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
    barrier = Barrier(2)
    def attempt(action):
        barrier.wait(timeout=10)
        try:
            return action(actor=_manager(), assignment_id=a.assignment_id, expected_version=1).status
        except (ConflictError, ValidationError):
            return "rejected"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [accept_assignment, cancel_assignment]))
    assert results.count("rejected") == 1
    with db_client.get_engine(qa_db).connect() as conn:
        row = conn.execute(text("select a.status, a.version, l.driver_name, l.truck_assigned from driver_assignments a join loads l on l.id=a.load_id where a.id=:id"), {"id": a.assignment_id}).one()
    assert row.version == 2
    if row.status == "Cancelled":
        assert not row.driver_name and not row.truck_assigned
    else:
        assert row.status == "Accepted" and row.driver_name == "Synthetic Assignment Driver" and row.truck_assigned == "OLD"


def test_alert_sweep_can_run_during_assignment_without_changing_eligibility(qa_db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import date, timedelta
    from threading import Event
    import db_client
    from application.assignments import commands
    from application.compliance import commands as compliance
    from application.compliance.queries import get_dispatch_eligibility

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 529)
    with db_client.get_engine(qa_db).connect() as conn:
        item_type = conn.execute(text("select item_type from compliance_item_types order by item_type limit 1")).scalar_one()
    item = compliance.upsert_compliance_item(expected_current_item_id=None, expected_current_version=None, actor=_manager(), driver_id=d.driver_id, item_type=item_type,
                                            expires_on=(date.today() + timedelta(days=7)).isoformat())
    compliance.verify_compliance_item(actor=_manager(), item_id=item.item_id, expected_version=1, decision="Verified")
    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("update compliance_item_types set is_mandatory_for_dispatch=true where item_type=:item"), {"item": item_type})
        conn.execute(text("update compliance_requirement_configuration set approved=true"))
    held, release = Event(), Event()
    real_check = commands.get_dispatch_eligibility
    def pause(driver_id, *, conn):
        result = real_check(driver_id, conn=conn)
        held.set()
        assert release.wait(10)
        return result
    monkeypatch.setattr(commands, "get_dispatch_eligibility", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(commands.create_assignment, actor=_manager(), driver_id=d.driver_id, load_id=529,
                             planned_starts_at="2098-01-02T08:00:00Z", planned_ends_at="2098-01-02T09:00:00Z")
        assert held.wait(10)
        try:
            result = pool.submit(compliance.run_compliance_alert_sweep).result(timeout=10)
            assert result.checked_thresholds == 3 and result.alerts_created == 3
        finally:
            release.set()
        assert future.result(timeout=10).status == "Proposed"
    assert get_dispatch_eligibility(d.driver_id).eligible


def test_apply_transition_creates_eligible_assignment_and_completes_it_on_delivery(qa_db):
    """The existing, canonical Dispatch Board write path (apply_transition,
    via application/loads/commands.py::transition_load) now also creates
    a driver_assignments row when driver_id is supplied, commits it in
    the same transaction as the loads write, and completes it
    system-side when the load reaches Completed - proving the safeguard
    is live on the existing path, not a separate parallel one."""
    import db_client
    from application.assignments.queries import list_assignments_for_load
    from application.loads.commands import transition_load

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 14, status="At Delivery")

    result = transition_load(
        14, None, actor=_manager(), driver="Synthetic Assignment Driver", truck="OLD",
        driver_id=d.driver_id, planned_starts_at="2026-01-25T08:00:00+00:00", planned_ends_at="2026-01-25T12:00:00+00:00",
    )
    assert result.ok is True

    assignments = list_assignments_for_load(14)
    assert len(assignments) == 1 and assignments[0].status == "Proposed"

    with db_client.get_engine(qa_db).begin() as conn:
        conn.execute(text("update driver_assignments set status = 'Accepted' where id = :id"), {"id": assignments[0].id})

    completion = transition_load(14, "Completed", actor=_manager())
    assert completion.ok is True

    completed = list_assignments_for_load(14)
    assert completed[0].status == "Completed"


def test_apply_transition_rejects_overlap_on_the_existing_path(qa_db):
    """Same canonical path as above - an overlap conflict surfaces as the
    same ConflictError class the dialog's existing optimistic-concurrency
    case already handles."""
    from application.exceptions import ConflictError
    from application.loads.commands import transition_load

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 15)
    _make_load(qa_db, 16)

    transition_load(15, None, actor=_manager(), driver="Synthetic Assignment Driver", truck="OLD",
                     driver_id=d.driver_id, planned_starts_at="2026-01-30T08:00:00+00:00", planned_ends_at="2026-01-30T12:00:00+00:00")

    with pytest.raises(ConflictError):
        transition_load(16, None, actor=_manager(), driver="Synthetic Assignment Driver", truck="OLD",
                         driver_id=d.driver_id, planned_starts_at="2026-01-30T10:00:00+00:00", planned_ends_at="2026-01-30T14:00:00+00:00")


def test_feature_flag_off_makes_driver_id_a_no_op_existing_behavior_unaffected(qa_db, monkeypatch):
    """Default-state regression (DEFINITION_OF_DONE.md's new rule): with
    the flag at its real shipped default (off), supplying driver_id must
    not create a driver_assignments row and must not change the existing
    driver/truck write's behavior at all."""
    monkeypatch.setenv("OWNER_OPERATOR_FEATURES_ENABLED", "false")
    from application.assignments.queries import list_assignments_for_load
    from application.loads.commands import transition_load

    d = _make_eligible_driver(qa_db)
    _make_load(qa_db, 17)

    result = transition_load(17, None, actor=_manager(), driver="Synthetic Assignment Driver", truck="OLD",
                              driver_id=d.driver_id, planned_starts_at="2026-02-15T08:00:00+00:00", planned_ends_at="2026-02-15T12:00:00+00:00")
    assert result.ok is True
    assert list_assignments_for_load(17) == []


def test_chassis_passthrough_has_no_assignment_side_effects(qa_db):
    import db_client
    from application.assignments.queries import list_assignments_for_load
    from application.loads.commands import transition_load

    _make_load(qa_db, 18)
    result = transition_load(18, None, actor=_manager(), chassis="CHS-100")
    assert result.ok is True
    with db_client.get_engine(qa_db).connect() as conn:
        chassis = conn.execute(text("select chassis from loads where id = 18")).scalar_one()
    assert chassis == "CHS-100"
    assert list_assignments_for_load(18) == []



def test_board_proposal_identity_conflicts_and_normal_dispatch_lifecycle(qa_db, monkeypatch):
    from fastapi.testclient import TestClient

    from api.main import app
    from application.assignments.queries import list_assignments_for_load
    from application.enrollments.commands import replace_truck

    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    monkeypatch.setenv("OWNER_OPERATOR_ELIGIBILITY_ENFORCED", "false")
    driver = _make_eligible_driver(qa_db)
    _make_load(qa_db, 601, status="Booking Verified")
    _make_load(qa_db, 602, status="Booking Verified")
    client = TestClient(app)
    path = "/api/v1/loads/601"
    request = {
        "driver": "Synthetic Assignment Driver", "truck": "OLD", "driver_id": driver.driver_id,
        "expected_enrollment_id": driver.enrollment_id, "expected_enrollment_version": 1,
        "expected_driver": "", "expected_truck": "",
        "planned_starts_at": "2098-01-02T08:00:00Z", "planned_ends_at": "2098-01-02T09:00:00Z",
    }

    # A replacement can reuse the truck number. The older enrollment version
    # still has to conflict before any proposal is inserted.
    change = replace_truck(actor=_manager(), enrollment_id=driver.enrollment_id,
                           expected_enrollment_version=1, truck_number="OLD")
    stale = client.post(path + "/assign-driver", json=request)
    assert stale.status_code == 409
    assert stale.json()["error"]["details"] == {"reason": "assignment_identity_changed"}
    assert list_assignments_for_load(601) == []

    request["expected_enrollment_version"] = change.new_enrollment_version
    assert client.post(path + "/assign-driver", json=request).status_code == 200
    stale = client.post(path + "/assign-driver", json=request)
    assert stale.status_code == 409
    assert stale.json()["error"]["details"] == {"reason": "stale_assignment"}
    overlap = client.post("/api/v1/loads/602/assign-driver", json=request)
    assert overlap.status_code == 409
    assert overlap.json()["error"]["details"] == {"reason": "assignment_overlap"}
    assert list_assignments_for_load(602) == []

    (assignment,) = list_assignments_for_load(601)
    lifecycle = f"/api/v1/assignments/{assignment.id}"
    assert client.post(path + "/transition", json={"new_status": "Ready to Dispatch"}).status_code == 422
    assert client.post(lifecycle + "/accept", json={"expected_version": 1}).status_code == 200
    for stage in ("Ready to Dispatch", "En Route to Pickup", "At Pickup",
                  "En Route to Delivery", "At Delivery", "Completed"):
        transition = client.post(path + "/transition", json={"new_status": stage, "override": False})
        assert transition.status_code == 200, transition.text
    (completed,) = list_assignments_for_load(601)
    assert completed.status == "Completed"
    response = client.post(lifecycle + "/release", json={"expected_version": completed.version})
    assert response.status_code == 200
    assert response.json()["status"] == "Released"
