"""CORS coverage for the separately hosted frontend origins."""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

ALLOWED_ORIGINS = [
    "https://tubemaxx.app",
    "https://www.tubemaxx.app",
]


@contextmanager
def cors_client(settings, tools_available):
    local_settings = settings.model_copy(
        update={"cors_allowed_origins": ALLOWED_ORIGINS}
    )
    app = create_app(
        local_settings,
        tool_detector=lambda _: tools_available,
    )
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("origin", ALLOWED_ORIGINS)
def test_cors_preflight_allows_exact_frontend_origins(
    settings, tools_available, origin
) -> None:
    with cors_client(settings, tools_available) as client:
        response = client.options(
            "/api/downloads",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-credentials"] == "true"
    assert "POST" in response.headers["access-control-allow-methods"]
    assert "content-type" in response.headers["access-control-allow-headers"].lower()
    assert response.headers["access-control-allow-origin"] != "*"


def test_cors_simple_request_allows_credentials(
    settings, tools_available
) -> None:
    with cors_client(settings, tools_available) as client:
        response = client.get(
            "/api/health",
            headers={"Origin": ALLOWED_ORIGINS[0]},
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGINS[0]
    assert response.headers["access-control-allow-credentials"] == "true"
    assert "origin" in response.headers.get("vary", "").lower()


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example",
        "https://tubemaxx.app.evil",
        "https://evil-tubemaxx.app",
        "http://tubemaxx.app",
        "null",
    ],
)
def test_cors_rejects_unlisted_origins(
    settings, tools_available, origin
) -> None:
    with cors_client(settings, tools_available) as client:
        preflight = client.options(
            "/api/downloads",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
            },
        )
        simple = client.get("/api/health", headers={"Origin": origin})

    assert preflight.status_code == 400
    assert "access-control-allow-origin" not in preflight.headers
    assert "access-control-allow-origin" not in simple.headers
