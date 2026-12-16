"""Regression tests for WebSocket origin, capability, and resource bounds."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import contextmanager
from contextlib import suppress

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.websocket import (
    ControlFrameRateLimiter,
    WebSocketConnectionLimitError,
    WebSocketConnectionRegistry,
    normalize_origin,
    origin_allowed,
)
from app.main import create_app
from tests.factories import video_info

VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
ORIGIN = "http://testserver"
GOOD_HEADERS = {"origin": ORIGIN}


def create_download(client: TestClient):
    return client.post(
        "/api/downloads",
        json={"url": VIDEO_URL, "container": "mp4"},
    )


def wait_for_terminal(client: TestClient, job_id: str, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/downloads/{job_id}")
        assert response.status_code == 200
        if response.json()["status"] in {"completed", "failed", "cancelled"}:
            return
        time.sleep(0.01)
    raise AssertionError("job did not reach a terminal state")


@contextmanager
def custom_client(settings, engine, downloader, tools_available, **updates):
    local_settings = settings.model_copy(update=updates)
    app = create_app(
        local_settings,
        tool_detector=lambda _: tools_available,
        media_engine=engine,
        download_executor=downloader,
    )
    with TestClient(app) as client:
        yield client


def start_active_job(client: TestClient, engine, downloader) -> str:
    engine.default_video = video_info()
    downloader.wait_after_progress = True
    response = create_download(client)
    assert response.status_code == 202
    assert downloader.entered.wait(timeout=3)
    return response.json()["job_id"]


def finish_job(client: TestClient, downloader, job_id: str) -> None:
    downloader.release.set()
    if client.app.state.downloads._jobs.get(job_id) is not None:
        with suppress(Exception):
            client.delete(f"/api/downloads/{job_id}")


def receive_until_disconnect(websocket) -> int:
    with pytest.raises(WebSocketDisconnect) as excinfo:
        while True:
            websocket.receive_json()
    return excinfo.value.code


def test_origin_normalization_is_exact_and_rejects_patterns() -> None:
    assert normalize_origin("HTTPS://Example.COM:443/") == "https://example.com"
    assert normalize_origin("http://127.0.0.1:5173") == "http://127.0.0.1:5173"
    assert normalize_origin("https://[::1]:8443") == "https://[::1]:8443"
    assert normalize_origin(None) is None
    assert normalize_origin("") is None
    assert normalize_origin("null") is None
    assert normalize_origin("*") is None
    assert normalize_origin("https://*.example.com") is None
    assert normalize_origin("https://example.com/path") is None
    assert normalize_origin("https://example.com?x=1") is None
    assert normalize_origin("https://user:pass@example.com") is None
    assert normalize_origin("ftp://example.com") is None

    allowed = ["https://example.com"]
    assert origin_allowed("https://example.com:443", allowed) is True
    assert origin_allowed("https://example.com.evil", allowed) is False
    assert origin_allowed("http://example.com", allowed) is False
    assert origin_allowed(None, allowed) is False


def test_registry_enforces_global_client_and_job_caps() -> None:
    registry = WebSocketConnectionRegistry(
        max_connections=2,
        max_connections_per_client=1,
        max_connections_per_job=2,
    )

    first = registry.acquire("client-a", "job-1")
    with pytest.raises(WebSocketConnectionLimitError) as client_error:
        registry.acquire("client-a", "job-2")
    assert client_error.value.scope == "client"

    second = registry.acquire("client-b", "job-1")
    with pytest.raises(WebSocketConnectionLimitError) as global_error:
        registry.acquire("client-c", "job-3")
    assert global_error.value.scope == "global"

    registry.release(first)
    registry.release(second)
    assert registry.active == 0
    assert registry.client_count("client-a") == 0
    assert registry.job_count("job-1") == 0


def test_control_frame_limiter_allows_a_small_burst_then_refills() -> None:
    limiter = ControlFrameRateLimiter(burst=2, refill_seconds=10.0, now=0.0)

    assert limiter.allow(0.0) is True
    assert limiter.allow(0.0) is True
    assert limiter.allow(0.0) is False
    assert limiter.allow(9.9) is False
    assert limiter.allow(10.0) is True
    assert limiter.allow(20.0) is True


def test_registry_shutdown_closes_many_sockets_concurrently() -> None:
    class SlowSocket:
        async def close(self, code: int) -> None:
            assert code == 1001
            await asyncio.sleep(0.05)

    async def run() -> tuple[float, WebSocketConnectionRegistry]:
        registry = WebSocketConnectionRegistry(
            max_connections=100,
            max_connections_per_client=100,
            max_connections_per_job=100,
        )
        for index in range(40):
            registry.acquire(f"client-{index}", f"job-{index}")
            registry.register(SlowSocket())
        started = time.monotonic()
        await registry.shutdown()
        return time.monotonic() - started, registry

    elapsed, registry = asyncio.run(run())

    assert elapsed < 0.5
    assert registry.active == 0
    assert registry.client_count("client-0") == 0
    assert registry.job_count("job-0") == 0


def test_registry_enforces_per_job_cap() -> None:
    registry = WebSocketConnectionRegistry(
        max_connections=3,
        max_connections_per_client=3,
        max_connections_per_job=1,
    )

    registry.acquire("client-a", "job-1")
    with pytest.raises(WebSocketConnectionLimitError) as excinfo:
        registry.acquire("client-b", "job-1")
    assert excinfo.value.scope == "job"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"origin": "https://evil.example"},
        {"origin": "null"},
        {"origin": "http://testserver.evil"},
    ],
)
def test_websocket_rejects_missing_or_disallowed_origin(client, engine, downloader, headers) -> None:
    job_id = start_active_job(client, engine, downloader)
    try:
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect(
                f"/api/ws/downloads/{job_id}", headers=headers
            ) as websocket:
                websocket.receive_json()
        assert excinfo.value.code == 4403
    finally:
        finish_job(client, downloader, job_id)


PRODUCTION_ORIGINS = [
    "https://tubemaxx.app",
    "https://www.tubemaxx.app",
]


@pytest.mark.parametrize("origin", PRODUCTION_ORIGINS)
def test_websocket_accepts_configured_production_origins(
    settings, engine, downloader, tools_available, origin
) -> None:
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        websocket_allowed_origins=PRODUCTION_ORIGINS,
    ) as client:
        job_id = start_active_job(client, engine, downloader)
        try:
            with client.websocket_connect(
                f"/api/ws/downloads/{job_id}",
                headers={"origin": origin},
            ) as websocket:
                event = websocket.receive_json()
                assert event["type"] == "snapshot"
                assert event["job"]["job_id"] == job_id
        finally:
            finish_job(client, downloader, job_id)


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
def test_websocket_rejects_non_exact_production_origins(
    settings, engine, downloader, tools_available, origin
) -> None:
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        websocket_allowed_origins=PRODUCTION_ORIGINS,
    ) as client:
        job_id = start_active_job(client, engine, downloader)
        try:
            with pytest.raises(WebSocketDisconnect) as excinfo:
                with client.websocket_connect(
                    f"/api/ws/downloads/{job_id}",
                    headers={"origin": origin},
                ) as websocket:
                    websocket.receive_json()
            assert excinfo.value.code == 4403
        finally:
            finish_job(client, downloader, job_id)


def test_websocket_accepts_valid_origin_and_job_cookie(client, engine, downloader) -> None:
    job_id = start_active_job(client, engine, downloader)
    try:
        with client.websocket_connect(
            f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
        ) as websocket:
            event = websocket.receive_json()
            assert event["type"] == "snapshot"
            assert event["job"]["job_id"] == job_id
    finally:
        finish_job(client, downloader, job_id)


def test_websocket_rejects_wrong_bearer_even_with_a_valid_cookie(client, engine, downloader) -> None:
    job_id = start_active_job(client, engine, downloader)
    try:
        headers = {
            **GOOD_HEADERS,
            "authorization": "Bearer " + "x" * 43,
        }
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect(
                f"/api/ws/downloads/{job_id}", headers=headers
            ) as websocket:
                websocket.receive_json()
        assert excinfo.value.code == 4404
    finally:
        finish_job(client, downloader, job_id)


def test_websocket_requires_a_capability(client, engine, downloader) -> None:
    job_id = start_active_job(client, engine, downloader)
    token = client.app.state.downloads._jobs[job_id]
    assert token.capability_digest
    try:
        client.cookies.clear()
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect(
                f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
            ) as websocket:
                websocket.receive_json()
        assert excinfo.value.code == 4404
    finally:
        downloader.release.set()


def test_websocket_per_job_connection_cap_closes_the_extra_socket(
    settings, engine, downloader, tools_available
) -> None:
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        websocket_max_connections=2,
        websocket_max_connections_per_client=2,
        websocket_max_connections_per_job=1,
    ) as client:
        job_id = start_active_job(client, engine, downloader)
        try:
            with client.websocket_connect(
                f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
            ) as first:
                assert first.receive_json()["type"] == "snapshot"
                with pytest.raises(WebSocketDisconnect) as excinfo:
                    with client.websocket_connect(
                        f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
                    ) as second:
                        second.receive_json()
                assert excinfo.value.code == 4429
        finally:
            finish_job(client, downloader, job_id)


def test_websocket_global_cap_is_applied(
    settings, engine, downloader, tools_available
) -> None:
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        websocket_max_connections=1,
        websocket_max_connections_per_client=1,
        websocket_max_connections_per_job=1,
    ) as client:
        job_id = start_active_job(client, engine, downloader)
        try:
            with client.websocket_connect(
                f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
            ) as first:
                assert first.receive_json()["type"] == "snapshot"
                with pytest.raises(WebSocketDisconnect) as excinfo:
                    with client.websocket_connect(
                        f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
                    ) as second:
                        second.receive_json()
                assert excinfo.value.code == 4429
        finally:
            finish_job(client, downloader, job_id)


def test_websocket_sends_heartbeats_and_closes_an_idle_peer(
    settings, engine, downloader, tools_available
) -> None:
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        websocket_heartbeat_seconds=0.05,
        websocket_idle_timeout_seconds=0.12,
    ) as client:
        job_id = start_active_job(client, engine, downloader)
        try:
            with client.websocket_connect(
                f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
            ) as websocket:
                assert websocket.receive_json()["type"] == "snapshot"
                assert websocket.receive_json()["type"] == "heartbeat"
                assert receive_until_disconnect(websocket) == 1001
        finally:
            finish_job(client, downloader, job_id)


def test_websocket_pong_keeps_an_otherwise_idle_peer_alive(
    settings, engine, downloader, tools_available
) -> None:
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        websocket_heartbeat_seconds=0.10,
        websocket_idle_timeout_seconds=0.30,
    ) as client:
        job_id = start_active_job(client, engine, downloader)
        try:
            with client.websocket_connect(
                f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
            ) as websocket:
                assert websocket.receive_json()["type"] == "snapshot"
                assert websocket.receive_json()["type"] == "heartbeat"
                websocket.send_text(json.dumps({"type": "pong"}))
                assert websocket.receive_json()["type"] == "heartbeat"
        finally:
            finish_job(client, downloader, job_id)


@pytest.mark.parametrize(
    ("message", "expected_code"),
    [
        ("not-json", 1008),
        (json.dumps({"type": "hello"}), 1008),
        (json.dumps({"type": "pong", "extra": True}), 1008),
        ("x" * 100, 1009),
    ],
)
def test_websocket_rejects_malformed_unknown_and_oversized_messages(
    settings,
    engine,
    downloader,
    tools_available,
    message,
    expected_code,
) -> None:
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        websocket_max_message_bytes=64,
    ) as client:
        job_id = start_active_job(client, engine, downloader)
        try:
            with client.websocket_connect(
                f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
            ) as websocket:
                assert websocket.receive_json()["type"] == "snapshot"
                websocket.send_text(message)
                assert receive_until_disconnect(websocket) == expected_code
        finally:
            finish_job(client, downloader, job_id)


def test_websocket_closes_an_excessive_pong_sender_and_releases_capacity(
    settings, engine, downloader, tools_available
) -> None:
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        websocket_heartbeat_seconds=0.10,
        websocket_idle_timeout_seconds=0.60,
        websocket_control_burst=2,
    ) as client:
        job_id = start_active_job(client, engine, downloader)
        manager = client.app.state.downloads
        registry = client.app.state.websocket_registry
        try:
            with client.websocket_connect(
                f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
            ) as websocket:
                assert websocket.receive_json()["type"] == "snapshot"
                assert websocket.receive_json()["type"] == "heartbeat"
                for _ in range(3):
                    websocket.send_text(json.dumps({"type": "pong"}))
                assert receive_until_disconnect(websocket) == 1008

            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and (
                registry.active or manager._subscribers.get(job_id)
            ):
                time.sleep(0.01)

            assert registry.active == 0
            assert registry.job_count(job_id) == 0
            assert not manager._subscribers.get(job_id)
        finally:
            finish_job(client, downloader, job_id)


def test_websocket_rejects_binary_messages(
    settings, engine, downloader, tools_available
) -> None:
    with custom_client(settings, engine, downloader, tools_available) as client:
        job_id = start_active_job(client, engine, downloader)
        try:
            with client.websocket_connect(
                f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
            ) as websocket:
                assert websocket.receive_json()["type"] == "snapshot"
                websocket.send_bytes(b"{}")
                assert receive_until_disconnect(websocket) == 1008
        finally:
            finish_job(client, downloader, job_id)


def test_websocket_cleanup_releases_counts_and_subscriptions(
    client, engine, downloader
) -> None:
    job_id = start_active_job(client, engine, downloader)
    manager = client.app.state.downloads
    registry = client.app.state.websocket_registry
    try:
        with client.websocket_connect(
            f"/api/ws/downloads/{job_id}", headers=GOOD_HEADERS
        ) as websocket:
            assert websocket.receive_json()["type"] == "snapshot"
            assert registry.active == 1
            assert registry.job_count(job_id) == 1
            assert manager._subscribers[job_id]

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and (
            registry.active or manager._subscribers.get(job_id)
        ):
            time.sleep(0.01)

        assert registry.active == 0
        assert registry.job_count(job_id) == 0
        assert not manager._subscribers.get(job_id)
    finally:
        finish_job(client, downloader, job_id)
