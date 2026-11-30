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
    db_client.require_disposable_qa_target(url)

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
    assert duplicate.status == "Accepted" and duplicate.changed is False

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
