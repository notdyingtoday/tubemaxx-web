"""Tests for the health endpoint."""

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.tools import ToolStatus, ToolsStatus


def test_health_returns_expected_shape(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "tubemax-api"
    assert payload["environment"] == "test"
    assert set(payload["tools"]) == {"ytdlp", "ffmpeg", "ffprobe"}
    assert payload["tools"]["ytdlp"] == {"available": True, "version": "2026.08.19", "error": None}


def test_health_reports_degraded_when_ytdlp_missing(settings, tools_missing) -> None:
    app = create_app(settings, tool_detector=lambda _: tools_missing)

    with TestClient(app) as client:
        payload = client.get("/api/health").json()

    assert payload["status"] == "degraded"
    assert payload["tools"]["ytdlp"] == {
        "available": False,
        "version": None,
        "error": "not_found",
    }
    assert payload["tools"]["ffmpeg"]["available"] is True


def test_health_does_not_expose_paths_or_environment(client: TestClient) -> None:
    body = client.get("/api/health").text.lower()

    for leaked in ("path", "c:\\", "/usr/", "secret", "env_file"):
        assert leaked not in body


def test_health_uses_startup_detection(settings) -> None:
    """Tool detection runs once at startup and is reused by the endpoint."""
    calls = []
    detected = ToolsStatus(
        ytdlp=ToolStatus(available=True, version="1.0"),
        ffmpeg=ToolStatus(available=True, version="1.0"),
        ffprobe=ToolStatus(available=True, version="1.0"),
    )

    def detector(_: Settings) -> ToolsStatus:
        calls.append(1)
        return detected

    app = create_app(settings, tool_detector=detector)

    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/health").status_code == 200

    assert len(calls) == 1


def test_unknown_api_route_returns_404(client: TestClient) -> None:
    assert client.get("/api/does-not-exist").status_code == 404
