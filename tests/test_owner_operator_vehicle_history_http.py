"""Phase 10D-5B: GET /api/v1/enrollments/{enrollment_id}/vehicle-history -
a thin wrapper over the already-certified application.enrollments.
queries::list_vehicle_history (no new query logic), gated the same as
DriverSensitiveOut's own current-vehicle fields (manager/admin only)."""
import json

from fastapi.testclient import TestClient
import pytest


def test_vehicle_history_requires_authentication(monkeypatch):
    monkeypatch.delenv("API_AUTH_DEV_MODE", raising=False)
    monkeypatch.delenv("API_AUTH_TOKENS", raising=False)
    from api.main import app

    response = TestClient(app).get("/api/v1/enrollments/1/vehicle-history")
    assert response.status_code == 401


@pytest.mark.parametrize(
    "role,expected", [("dispatcher", 403), ("accounting", 403), ("manager", 200), ("admin", 200)]
)
def test_vehicle_history_role_projection(monkeypatch, role, expected):
    import application.enrollments.models as models
    import api.routers.enrollments as router

    monkeypatch.delenv("API_AUTH_DEV_MODE", raising=False)
    monkeypatch.setenv("API_AUTH_TOKENS", json.dumps([{"token": "test", "actor": "qa@example.test", "role": role}]))
    monkeypatch.setattr(
        router,
        "list_vehicle_history",
        lambda enrollment_id: [
            models.VehicleRecord(
                id=1, enrollment_id=enrollment_id, truck_number="TX-100", vin="1HGCM82633A004352",
                license_plate="ABC-123", truck_year=2020, truck_make="Freightliner", truck_weight=33000.0,
                truck_value=90000.0, registration_number="REG-1", registration_expires_on="2027-01-01",
                last_inspection_on="2026-06-01", inspection_result="Pass", suitability_status="Verified",
                ended_at=None, ended_at_unknown=False, version=3,
            )
        ],
    )

    from api.main import app

    response = TestClient(app).get(
        "/api/v1/enrollments/1/vehicle-history", headers={"Authorization": "Bearer test"}
    )
    assert response.status_code == expected
    if expected == 200:
        body = response.json()
        assert len(body) == 1
        assert body[0]["vin"] == "1HGCM82633A004352"
        assert body[0]["enrollment_id"] == 1
        # Phase 10D-5C: version must be present so the suitability-verify
        # UI can submit it as expected_version - omitting it here would
        # silently reintroduce the gap verify_vehicle_suitability's
        # own expected_version check depends on.
        assert body[0]["version"] == 3


def test_vehicle_history_empty_list_returns_empty_array(monkeypatch):
    import api.routers.enrollments as router

    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    monkeypatch.setattr(router, "list_vehicle_history", lambda enrollment_id: [])

    from api.main import app

    response = TestClient(app).get("/api/v1/enrollments/1/vehicle-history")
    assert response.status_code == 200
    assert response.json() == []
