from fastapi.testclient import TestClient
import pytest


@pytest.mark.parametrize('path,payload', [
    ('/api/v1/drivers', {'driver_name': 'Synthetic', 'enrollment_started_at_unknown': True, 'driver_number': 17}),
    ('/api/v1/drivers/1/enrollments', {'started_at_unknown': True, 'driver_number': 17}),
    ('/api/v1/drivers', {'driver_name': 'Synthetic', 'unexpected': 'x'}),
    ('/api/v1/drivers/1/enrollments', {'started_at_unknown': True, 'unexpected': 'x'}),
])
def test_create_rejects_extra_fields(monkeypatch, path, payload):
    monkeypatch.setenv('API_AUTH_DEV_MODE', 'true')
    from api.main import app
    assert TestClient(app).post(path, json=payload).status_code == 422
