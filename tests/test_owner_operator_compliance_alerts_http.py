"""Phase 10D-5C: GET /api/v1/drivers/{driver_id}/compliance/alerts - a
thin wrapper over the already-certified application.compliance.
queries::list_compliance_alerts (10D-3, no new query logic), gated the
same tier as the compliance history endpoint (manager/admin only,
since triggered_at is a date)."""
import json

from fastapi.testclient import TestClient
import pytest


def test_compliance_alerts_requires_authentication(monkeypatch):
    monkeypatch.delenv("API_AUTH_DEV_MODE", raising=False)
    monkeypatch.delenv("API_AUTH_TOKENS", raising=False)
    from api.main import app

    response = TestClient(app).get("/api/v1/drivers/1/compliance/alerts")
    assert response.status_code == 401


@pytest.mark.parametrize(
    "role,expected",
    [("dispatcher", 403), ("accounting", 403), ("manager", 200), ("admin", 200)],
)
def test_compliance_alerts_role_matrix(monkeypatch, role, expected):
    import application.compliance.models as models
    import api.routers.compliance as router

    monkeypatch.delenv("API_AUTH_DEV_MODE", raising=False)
    monkeypatch.setenv("API_AUTH_TOKENS", json.dumps([{"token": "test", "actor": "qa@example.test", "role": role}]))
    monkeypatch.setattr(
        router,
        "list_compliance_alerts",
        lambda *, driver_id, unacknowledged_only: [
            models.ComplianceAlertRecord(
                id=1, compliance_item_id=5, item_type="CDL", is_current=True, threshold_days=30,
                triggered_at="2026-11-01", acknowledged_at=None, acknowledged_by=None,
            )
        ],
    )

    from api.main import app

    response = TestClient(app).get(
        "/api/v1/drivers/1/compliance/alerts", headers={"Authorization": "Bearer test"}
    )
    assert response.status_code == expected
    if expected == 200:
        body = response.json()
        assert len(body) == 1
        assert body[0]["threshold_days"] == 30
        assert body[0]["compliance_item_id"] == 5
        assert (body[0]["item_type"], body[0]["is_current"]) == ("CDL", True)


def test_compliance_alerts_empty_list_returns_empty_array(monkeypatch):
    import api.routers.compliance as router

    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    monkeypatch.setattr(router, "list_compliance_alerts", lambda *, driver_id, unacknowledged_only: [])

    from api.main import app

    response = TestClient(app).get("/api/v1/drivers/1/compliance/alerts")
    assert response.status_code == 200
    assert response.json() == []


def test_compliance_alerts_default_includes_acknowledged(monkeypatch):
    """unacknowledged_only defaults to False here (full history view),
    unlike list_compliance_alerts' own default of True - the endpoint
    passes the query param through explicitly rather than relying on
    the underlying function's default."""
    import api.routers.compliance as router

    captured = {}

    def fake_list_compliance_alerts(*, driver_id, unacknowledged_only):
        captured["unacknowledged_only"] = unacknowledged_only
        return []

    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    monkeypatch.setattr(router, "list_compliance_alerts", fake_list_compliance_alerts)

    from api.main import app

    TestClient(app).get("/api/v1/drivers/1/compliance/alerts")
    assert captured["unacknowledged_only"] is False
