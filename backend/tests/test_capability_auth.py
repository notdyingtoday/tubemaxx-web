"""Regression tests for per-job capability authorization."""

from __future__ import annotations

import base64
import logging
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.core.capabilities import JOB_COOKIE_NAME
from app.main import create_app
from tests.factories import playlist_info, video_info

VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLexample1234567890"


def create_video(client: TestClient):
    return client.post(
        "/api/downloads",
        json={"url": VIDEO_URL, "container": "mp4"},
    )


def create_playlist(client: TestClient):
    return client.post(
        "/api/downloads",
        json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
    )


def wait_for(client: TestClient, job_id: str, statuses: set[str], timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    latest = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/downloads/{job_id}")
        assert response.status_code == 200
        latest = response.json()
        if latest["status"] in statuses:
            return latest
        time.sleep(0.01)
    raise AssertionError(f"Job did not reach {statuses}; latest={latest}")


def configure_playlist(engine) -> None:
    engine.playlist_result = playlist_info(
        entries=[
            {
                "id": "vid00000001",
                "title": "Item 1",
                "url": "https://www.youtube.com/watch?v=vid00000001",
            }
        ],
        playlist_count=1,
    )
    engine.video_results["https://www.youtube.com/watch?v=vid00000001"] = video_info(
        id="vid00000001",
        title="Item 1",
        webpage_url="https://www.youtube.com/watch?v=vid00000001",
    )


@contextmanager
def prod_client(settings, engine, downloader, tools_available):
    local_settings = settings.model_copy(
        update={
            "environment": "production",
            "websocket_allowed_origins": ["https://testserver"],
            "download_rate_limit": "4M",
            "ffmpeg_approved_versions": (
                [tools_available.ffmpeg.version]
                if tools_available.ffmpeg.version
                else []
            ),
            "ffprobe_approved_versions": (
                [tools_available.ffprobe.version]
                if tools_available.ffprobe.version
                else []
            ),
        }
    )
    app = create_app(
        local_settings,
        tool_detector=lambda _: tools_available,
        media_engine=engine,
        download_executor=downloader,
    )
    with TestClient(app, base_url="https://testserver") as client:
        yield client


def test_creation_returns_a_256_bit_capability_without_exposing_it_in_urls(
    client, engine
) -> None:
    engine.default_video = video_info()

    response = create_video(client)

    assert response.status_code == 202
    token = response.headers["x-tubemax-capability"]
    decoded = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    assert len(decoded) == 32
    assert token not in response.text
    assert response.headers["location"] == f"/api/downloads/{response.json()['job_id']}"
    assert "capability" not in response.json()

    job = client.app.state.downloads._jobs[response.json()["job_id"]]
    assert job.capability_digest != token.encode()
    assert token not in repr(job)
    assert response.headers["cache-control"] == "private, no-store"


def _assert_no_store(response) -> None:
    assert response.headers["cache-control"] == "private, no-store"
    vary = response.headers.get("vary", "").lower()
    assert "cookie" in vary
    assert "authorization" in vary


def test_all_download_endpoints_and_error_paths_are_not_cacheable(client, engine) -> None:
    engine.default_video = video_info()
    configure_playlist(engine)

    video = create_video(client)
    video_id = video.json()["job_id"]
    video_snapshot = wait_for(client, video_id, {"completed"})
    _assert_no_store(video)

    playlist = create_playlist(client)
    playlist_id = playlist.json()["job_id"]
    wait_for(client, playlist_id, {"completed"})
    _assert_no_store(playlist)

    _assert_no_store(client.get(f"/api/downloads/{video_id}"))
    _assert_no_store(client.delete(f"/api/downloads/{video_id}"))
    _assert_no_store(
        client.get(
            f"/api/downloads/{video_id}/files/"
            f"{video_snapshot['files'][0]['file_id']}"
        )
    )
    _assert_no_store(client.get(f"/api/downloads/{playlist_id}/archive"))
    _assert_no_store(client.post("/api/downloads", json={}))
    _assert_no_store(
        client.post(
            "/api/downloads",
            content=b"x" * 70000,
            headers={"content-type": "application/json"},
        )
    )

    client.cookies.clear()
    unauthorized = client.get(f"/api/downloads/{video_id}")
    assert unauthorized.status_code == 404
    _assert_no_store(unauthorized)


def test_browser_cookies_are_path_scoped_and_httponly(client, engine) -> None:
    engine.default_video = video_info()

    response = create_video(client)

    cookies = response.headers.get_list("set-cookie")
    assert len(cookies) == 2
    job_id = response.json()["job_id"]
    expected_paths = {
        f"path=/api/downloads/{job_id}",
        f"path=/api/ws/downloads/{job_id}",
    }
    seen_paths = set()
    for cookie in cookies:
        lowered = cookie.lower()
        assert lowered.startswith(f"{JOB_COOKIE_NAME}=")
        assert "httponly" in lowered
        assert "samesite=strict" in lowered
        assert "secure" not in lowered
        seen_paths.add(next(part.strip() for part in cookie.split(";") if part.strip().lower().startswith("path=")).lower())
    assert seen_paths == expected_paths


def test_production_cookies_are_secure(settings, engine, downloader, tools_available) -> None:
    engine.default_video = video_info()

    with prod_client(settings, engine, downloader, tools_available) as client:
        response = create_video(client)

    assert response.status_code == 202
    assert all(
        "secure" in cookie.lower()
        for cookie in response.headers.get_list("set-cookie")
    )


def test_unauthorized_job_operations_share_one_not_found_response(
    client, engine
) -> None:
    engine.default_video = video_info()
    configure_playlist(engine)

    video = create_video(client)
    video_snapshot = wait_for(client, video.json()["job_id"], {"completed"})
    playlist = create_playlist(client)
    playlist_snapshot = wait_for(client, playlist.json()["job_id"], {"completed"})

    client.cookies.clear()

    requests = [
        ("GET", f"/api/downloads/{video_snapshot['job_id']}", None),
        ("DELETE", f"/api/downloads/{video_snapshot['job_id']}", None),
        (
            "GET",
            f"/api/downloads/{video_snapshot['job_id']}/files/"
            f"{video_snapshot['files'][0]['file_id']}",
            None,
        ),
        ("GET", f"/api/downloads/{playlist_snapshot['job_id']}/archive", None),
    ]
    responses = [
        client.request(method, path, json=payload)
        for method, path, payload in requests
    ]

    assert {response.status_code for response in responses} == {404}
    assert {
        (response.json()["error"]["code"], response.json()["error"]["message"])
        for response in responses
    } == {("job_not_found", "That download job does not exist.")}


@pytest.mark.parametrize(
    "authorization",
    [
        "",
        "Basic dXNlcjpwYXNz",
        "Bearer ",
        "Bearer not-a-valid-token",
        "Bearer " + "x" * 2000,
        "Bearer " + "!" * 40,
    ],
)
def test_missing_malformed_and_invalid_capabilities_are_rejected(
    client, engine, authorization
) -> None:
    engine.default_video = video_info()
    response = create_video(client)
    job_id = response.json()["job_id"]
    wait_for(client, job_id, {"completed"})

    headers = {"Authorization": authorization}
    result = client.get(f"/api/downloads/{job_id}", headers=headers)

    assert result.status_code == 404
    assert result.json()["error"]["code"] == "job_not_found"


def test_cross_job_capability_substitution_is_rejected(client, engine) -> None:
    engine.default_video = video_info()

    first = create_video(client)
    second = create_video(client)
    first_id = first.json()["job_id"]
    second_id = second.json()["job_id"]
    first_capability = first.headers["x-tubemax-capability"]
    second_capability = second.headers["x-tubemax-capability"]
    wait_for(client, first_id, {"completed"})
    wait_for(client, second_id, {"completed"})

    first_with_second = client.get(
        f"/api/downloads/{first_id}",
        headers={"Authorization": f"Bearer {second_capability}"},
    )
    second_with_first = client.get(
        f"/api/downloads/{second_id}",
        headers={"Authorization": f"Bearer {first_capability}"},
    )
    cancel_with_other = client.delete(
        f"/api/downloads/{second_id}",
        headers={"Authorization": f"Bearer {first_capability}"},
    )

    assert first_with_second.status_code == 404
    assert second_with_first.status_code == 404
    assert cancel_with_other.status_code == 404
    assert first_with_second.json() == second_with_first.json() == cancel_with_other.json()


def test_bearer_capabilities_work_without_browser_cookies_and_are_job_scoped(
    client, engine
) -> None:
    engine.default_video = video_info()
    configure_playlist(engine)

    video = create_video(client)
    video_id = video.json()["job_id"]
    video_capability = video.headers["x-tubemax-capability"]
    video_snapshot = wait_for(client, video_id, {"completed"})
    playlist = create_playlist(client)
    playlist_id = playlist.json()["job_id"]
    playlist_capability = playlist.headers["x-tubemax-capability"]
    wait_for(client, playlist_id, {"completed"})

    client.cookies.clear()

    video_status = client.get(
        f"/api/downloads/{video_id}",
        headers={"Authorization": f"Bearer {video_capability}"},
    )
    video_file = client.get(
        f"/api/downloads/{video_id}/files/{video_snapshot['files'][0]['file_id']}",
        headers={"Authorization": f"Bearer {video_capability}"},
    )
    playlist_archive = client.get(
        f"/api/downloads/{playlist_id}/archive",
        headers={"Authorization": f"Bearer {playlist_capability}"},
    )
    cross_job_archive = client.get(
        f"/api/downloads/{playlist_id}/archive",
        headers={"Authorization": f"Bearer {video_capability}"},
    )

    assert video_status.status_code == 200
    assert video_file.status_code == 200
    assert video_file.content
    assert playlist_archive.status_code == 200
    assert playlist_archive.content.startswith(b"PK")
    assert cross_job_archive.status_code == 404


def test_capability_expires_with_the_job_retention_window(client, engine) -> None:
    engine.default_video = video_info()
    response = create_video(client)
    job_id = response.json()["job_id"]
    token = response.headers["x-tubemax-capability"]
    wait_for(client, job_id, {"completed"})

    job = client.app.state.downloads._jobs[job_id]
    job.completed_at = datetime.now(timezone.utc) - timedelta(
        seconds=client.app.state.settings.download_retention_seconds + 1
    )

    expired = client.get(
        f"/api/downloads/{job_id}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert expired.status_code == 404
    assert expired.json()["error"]["code"] == "job_not_found"


def test_capabilities_are_not_logged_and_do_not_appear_in_errors(
    client, engine, caplog
) -> None:
    engine.default_video = video_info()
    response = create_video(client)
    job_id = response.json()["job_id"]
    token = response.headers["x-tubemax-capability"]
    wait_for(client, job_id, {"completed"})

    caplog.set_level(logging.DEBUG)
    accepted = client.get(
        f"/api/downloads/{job_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    rejected = client.get(
        f"/api/downloads/{job_id}",
        headers={"Authorization": "Bearer " + token[:-1] + "x"},
    )

    assert accepted.status_code == 200
    assert rejected.status_code == 404
    assert token not in caplog.text
    assert token not in rejected.text
    assert "x-tubemax-capability" not in caplog.text.lower()
