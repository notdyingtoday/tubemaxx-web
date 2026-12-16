"""Smoke test that the app factory wires the API prefix correctly."""

from fastapi.testclient import TestClient

from app.main import create_app


def test_health_is_not_served_without_api_prefix(settings, tools_available) -> None:
    app = create_app(settings, tool_detector=lambda _: tools_available)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 404
        assert client.get("/api/health").status_code == 200
