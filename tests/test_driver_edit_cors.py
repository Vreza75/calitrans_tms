
"""Browser preflight for the 10D-5B driver edit endpoints."""
from pathlib import Path
import runpy

from fastapi.testclient import TestClient
import pytest


@pytest.mark.parametrize("route", ["profile", "contact"])
def test_driver_patch_preflight_allows_the_configured_origin(monkeypatch, route):
    origin = "http://localhost:3000"
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", origin)
    api_main = Path(__file__).resolve().parents[1] / "api" / "main.py"
    app = runpy.run_path(str(api_main))["app"]

    response = TestClient(app).options(
        f"/api/v1/drivers/1/{route}",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "PATCH",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert "PATCH" in response.headers["access-control-allow-methods"]
