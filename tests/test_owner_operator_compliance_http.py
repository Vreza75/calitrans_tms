from fastapi.testclient import TestClient
import pytest


@pytest.mark.parametrize('path,payload', [
    ('/api/v1/drivers/1/compliance', {'item_type': 'CDL', 'unexpected': 'x'}),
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
    response = TestClient(app).post('/api/v1/drivers/1/compliance', json={})
    assert response.status_code == 422
