from fastapi.testclient import TestClient
import pytest


@pytest.mark.parametrize('path,payload', [
    ('/api/v1/drivers/1/compliance', {'item_type': 'CDL', 'expected_current_item_id': None, 'expected_current_version': None, 'unexpected': 'x'}),
    ('/api/v1/compliance/1/verify', {'expected_version': 1, 'decision': 'Verified', 'unexpected': 'x'}),
    ('/api/v1/vehicle-history/1/suitability', {'expected_version': 1, 'decision': 'Verified', 'unexpected': 'x'}),
    ('/api/v1/compliance/item-types/CDL/mandatory', {'expected_is_mandatory': False, 'is_mandatory': True, 'unexpected': 'x'}),
])
def test_compliance_endpoints_reject_extra_fields(monkeypatch, path, payload):
    monkeypatch.setenv('API_AUTH_DEV_MODE', 'true')
    from api.main import app
    assert TestClient(app).post(path, json=payload).status_code == 422


@pytest.mark.parametrize('method,path', [
    ('get', '/api/v1/drivers/1/compliance'),
    ('get', '/api/v1/drivers/1/compliance/history'),
    ('get', '/api/v1/drivers/1/eligibility'),
    ('get', '/api/v1/compliance/item-types'),
    ('post', '/api/v1/drivers/1/compliance'),
    ('post', '/api/v1/compliance/1/verify'),
    ('post', '/api/v1/vehicle-history/1/suitability'),
    ('post', '/api/v1/compliance/item-types/CDL/mandatory'),
])
def test_compliance_endpoints_require_authentication(monkeypatch, method, path):
    monkeypatch.delenv('API_AUTH_DEV_MODE', raising=False)
    monkeypatch.delenv('API_AUTH_TOKENS', raising=False)
    from api.main import app
    client = TestClient(app)
    if method == 'post':
        response = client.post(path, json={})
    else:
        response = client.get(path)
    assert response.status_code == 401


def test_upsert_compliance_item_missing_item_type_rejected(monkeypatch):
    monkeypatch.setenv('API_AUTH_DEV_MODE', 'true')
    from api.main import app
    response = TestClient(app).post('/api/v1/drivers/1/compliance', json={'expected_current_item_id': None, 'expected_current_version': None})
    assert response.status_code == 422


@pytest.mark.parametrize('role,expected', [('dispatcher', 200), ('manager', 200), ('admin', 200), ('accounting', 403)])
def test_eligibility_role_projection(monkeypatch, role, expected):
    import json
    from application.compliance.models import EligibilityResult, EligibilityBlockingReason
    import api.routers.compliance as router
    from api.main import app
    monkeypatch.delenv('API_AUTH_DEV_MODE', raising=False)
    monkeypatch.setenv('API_AUTH_TOKENS', json.dumps([{'token': 'test', 'actor': 'qa@example.test', 'role': role}]))
    monkeypatch.setattr(router, 'get_dispatch_eligibility', lambda driver_id: EligibilityResult(
        eligible=False, decision='UNCONFIGURED', blocking_item_types=[],
        blocking_reasons=[EligibilityBlockingReason('REQUIREMENTS_UNCONFIGURED')]))
    response = TestClient(app).get('/api/v1/drivers/1/eligibility', headers={'Authorization': 'Bearer test'})
    assert response.status_code == expected
    if expected == 200:
        assert response.json() == {'eligible': False, 'decision': 'UNCONFIGURED', 'blocking_item_types': [],
                                   'blocking_reasons': [{'code': 'REQUIREMENTS_UNCONFIGURED', 'item_type': None}]}



@pytest.mark.parametrize("precondition", [
    {},
    {"expected_current_item_id": None},
    {"expected_current_version": None},
    {"expected_current_item_id": 1, "expected_current_version": None},
    {"expected_current_item_id": None, "expected_current_version": 1},
    {"expected_current_item_id": 1, "expected_current_version": 0},
])
def test_compliance_requires_explicit_valid_precondition(monkeypatch, precondition):
    monkeypatch.setenv("API_AUTH_DEV_MODE", "true")
    from api.main import app

    response = TestClient(app).post("/api/v1/drivers/1/compliance", json={"item_type": "CDL", **precondition})
    assert response.status_code == 422
