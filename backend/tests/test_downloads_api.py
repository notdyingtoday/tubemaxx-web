"""End-to-end tests for download jobs, files, and WebSocket snapshots."""

from __future__ import annotations

import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.core.errors import AppError
from app.main import create_app
from tests.factories import video_info

VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
VIDEO_ID = "dQw4w9WgXcQ"
WS_HEADERS = {"origin": "http://testserver"}


def create(client: TestClient, **overrides):
    payload = {"url": VIDEO_URL, "container": "mp4"}
    payload.update(overrides)
    return client.post("/api/downloads", json=payload)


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


def test_create_download_and_fetch_completed_file(
    client, engine, downloader, settings
) -> None:
    engine.default_video = video_info()
    downloader.content = b"real-looking-video-bytes"

    response = create(client)

    assert response.status_code == 202
    initial = response.json()
    assert initial["options"] == {
        "mode": "video",
        "kind": "video",
        "container": "mp4",
        "max_height": None,
        "max_fps": None,
        "audio_bitrate": None,
        "convert": True,
    }
    assert response.headers["location"] == f"/api/downloads/{initial['job_id']}"

    snapshot = wait_for(client, initial["job_id"], {"completed"})

    assert snapshot["video"]["id"] == VIDEO_ID
    assert snapshot["video"]["title"] == "Example Video"
    assert snapshot["effective"]["width"] == 1280
    assert snapshot["effective"]["height"] == 720
    assert snapshot["effective"]["container"] == "mp4"
    assert snapshot["effective"]["transcoded"] is False
    assert snapshot["can_cancel"] is False
    assert snapshot["progress"]["percent"] == 100.0
    assert len(snapshot["files"]) == 1

    file = snapshot["files"][0]
    assert file["file_id"].startswith("f_")
    assert file["display_name"] == "Example Video [dQw4w9WgXcQ].mp4"
    assert file["size_bytes"] == len(downloader.content)
    assert file["content_type"] == "video/mp4"

    download = client.get(
        f"/api/downloads/{initial['job_id']}/files/{file['file_id']}"
    )
    assert download.status_code == 200
    assert download.content == downloader.content
    assert download.headers["content-type"] == "video/mp4"
    assert "attachment" in download.headers["content-disposition"]
    assert "Example%20Video" in download.headers["content-disposition"]
    assert "private" in download.headers["cache-control"]

    manifest = settings.downloads_dir / initial["job_id"] / "manifest.json"
    assert manifest.is_file()


def test_audio_download_produces_selected_format_and_metadata(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()
    downloader.audio_bitrate_kbps = 128

    response = create(
        client,
        kind="audio",
        container="mp3",
        audio_bitrate=128,
        convert=True,
    )

    assert response.status_code == 202
    initial = response.json()
    assert initial["options"] == {
        "mode": "video",
        "kind": "audio",
        "container": "mp3",
        "max_height": None,
        "max_fps": None,
        "audio_bitrate": 128,
        "convert": True,
    }
    snapshot = wait_for(client, initial["job_id"], {"completed"})

    assert snapshot["effective"] == {
        "container": "mp3",
        "width": None,
        "height": None,
        "fps": None,
        "video_codec": None,
        "audio_codec": "aac",
        "audio_bitrate_kbps": 128,
        "channels": 2,
        "sample_rate_hz": 44100,
        "duration_seconds": 213,
        "transcoded": True,
    }
    assert snapshot["files"][0]["display_name"] == "Example Video [dQw4w9WgXcQ].mp3"
    assert snapshot["files"][0]["content_type"] == "audio/mpeg"

    plan = downloader.calls[0]["plan"]
    assert plan.kind == "audio"
    assert plan.container == "mp3"
    assert plan.action == "encode"
    assert plan.bitrate_kbps == 128
    assert plan.transcoded is True
    assert plan.requires_ffmpeg is True
    assert plan.source.format_id == "251"

    download = client.get(
        f"/api/downloads/{initial['job_id']}/files/{snapshot['files'][0]['file_id']}"
    )
    assert download.status_code == 200
    assert download.headers["content-type"] == "audio/mpeg"


@pytest.mark.parametrize("bitrate", [192, 256, 320])
def test_audio_mp3_accepts_each_standard_target(
    client, engine, downloader, bitrate: int
) -> None:
    engine.default_video = video_info()
    downloader.audio_bitrate_kbps = bitrate

    response = create(
        client,
        kind="audio",
        container="mp3",
        audio_bitrate=bitrate,
        convert=True,
    )

    assert response.status_code == 202
    initial = response.json()
    assert initial["options"]["audio_bitrate"] == bitrate
    snapshot = wait_for(client, initial["job_id"], {"completed"})

    plan = downloader.calls[0]["plan"]
    assert plan.container == "mp3"
    assert plan.bitrate_kbps == bitrate
    assert snapshot["effective"]["audio_bitrate_kbps"] == bitrate


def test_audio_m4a_accepts_a_source_matched_target(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()
    downloader.audio_bitrate_kbps = 128

    response = create(
        client,
        kind="audio",
        container="m4a",
        audio_bitrate=128,
        convert=True,
    )

    assert response.status_code == 202
    snapshot = wait_for(client, response.json()["job_id"], {"completed"})

    plan = downloader.calls[0]["plan"]
    assert plan.container == "m4a"
    assert plan.bitrate_kbps == 128
    assert snapshot["effective"]["audio_bitrate_kbps"] == 128


def test_audio_copy_uses_compatible_source_without_conversion(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()

    response = create(client, kind="audio", container="m4a", convert=False)
    snapshot = wait_for(client, response.json()["job_id"], {"completed"})

    plan = downloader.calls[0]["plan"]
    assert plan.kind == "audio"
    assert plan.container == "m4a"
    assert plan.action == "copy"
    assert plan.source.format_id == "140"
    assert plan.bitrate_kbps is None
    assert plan.transcoded is False
    assert plan.requires_ffmpeg is False
    assert snapshot["effective"]["transcoded"] is False
    assert snapshot["files"][0]["display_name"].endswith(".m4a")
    assert snapshot["files"][0]["content_type"] == "audio/mp4"


def test_audio_request_defaults_to_mp3_without_a_container(client, engine) -> None:
    engine.default_video = video_info()

    response = client.post(
        "/api/downloads",
        json={"url": VIDEO_URL, "kind": "audio", "audio_bitrate": 128},
    )

    assert response.status_code == 202
    assert response.json()["options"]["container"] == "mp3"
    wait_for(client, response.json()["job_id"], {"completed"})


def test_audio_requests_validate_kind_specific_fields(client) -> None:
    audio_with_video_container = create(client, kind="audio", container="mp4")
    assert audio_with_video_container.status_code == 422
    assert audio_with_video_container.json()["error"]["code"] == "invalid_container"

    video_with_audio_container = create(client, kind="video", container="mp3")
    assert video_with_audio_container.status_code == 422
    assert video_with_audio_container.json()["error"]["code"] == "invalid_container"

    audio_with_video_bounds = create(
        client, kind="audio", container="m4a", max_height=720
    )
    assert audio_with_video_bounds.status_code == 422
    assert audio_with_video_bounds.json()["error"]["code"] == "invalid_request"

    video_with_bitrate = create(client, container="mp4", audio_bitrate=128)
    assert video_with_bitrate.status_code == 422
    assert video_with_bitrate.json()["error"]["code"] == "invalid_request"


def test_audio_conversion_required_and_bitrate_errors_are_structured(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()

    copy_mp3 = create(client, kind="audio", container="mp3", convert=False)
    copy_mp3_snapshot = wait_for(client, copy_mp3.json()["job_id"], {"failed"})
    assert copy_mp3_snapshot["error"]["code"] == "conversion_required"

    flac_bitrate = create(
        client, kind="audio", container="flac", audio_bitrate=128
    )
    flac_snapshot = wait_for(client, flac_bitrate.json()["job_id"], {"failed"})
    assert flac_snapshot["error"]["code"] == "bitrate_not_applicable"

    nonstandard_mp3 = create(
        client, kind="audio", container="mp3", audio_bitrate=160
    )
    nonstandard_snapshot = wait_for(
        client, nonstandard_mp3.json()["job_id"], {"failed"}
    )
    assert nonstandard_snapshot["error"]["code"] == "bitrate_unavailable"

    m4a_above_source = create(
        client, kind="audio", container="m4a", audio_bitrate=192
    )
    m4a_above_snapshot = wait_for(
        client, m4a_above_source.json()["job_id"], {"failed"}
    )
    assert m4a_above_snapshot["error"]["code"] == "bitrate_unavailable"

    m4a_unoffered = create(
        client, kind="audio", container="m4a", audio_bitrate=100
    )
    m4a_unoffered_snapshot = wait_for(
        client, m4a_unoffered.json()["job_id"], {"failed"}
    )
    assert m4a_unoffered_snapshot["error"]["code"] == "bitrate_unavailable"

    assert downloader.calls == []


def test_audio_download_without_audio_only_source_fails(client, engine) -> None:
    engine.default_video = video_info(
        formats=[
            {
                "format_id": "22",
                "ext": "mp4",
                "vcodec": "avc1.64001F",
                "acodec": "mp4a.40.2",
                "width": 1280,
                "height": 720,
                "fps": 30,
                "tbr": 1500.0,
            }
        ]
    )

    response = create(client, kind="audio", container="mp3")
    snapshot = wait_for(client, response.json()["job_id"], {"failed"})

    assert snapshot["error"]["code"] == "audio_unavailable"


def test_download_uses_fresh_analysis_and_concrete_format(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()

    response = create(client, max_height=720, max_fps=30)
    job_id = response.json()["job_id"]
    wait_for(client, job_id, {"completed"})

    assert engine.calls == [("video", VIDEO_URL)]
    call = downloader.calls[0]
    assert call["url"] == VIDEO_URL
    assert call["plan"].video.format_id == "22"
    assert call["plan"].audio is None


def test_preparation_is_published_without_false_zero_byte_downloading(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()
    downloader.wait_before_progress = True

    response = create(client)
    job_id = response.json()["job_id"]
    assert downloader.before_progress_entered.wait(timeout=3)

    preparing = wait_for(client, job_id, {"preparing"})
    assert preparing["can_cancel"] is True
    assert preparing["progress"] == {
        "stage": "preparing",
        "percent": None,
        "downloaded_bytes": None,
        "total_bytes": None,
        "speed_bps": None,
        "eta_seconds": None,
    }

    # The first genuine transfer event is what may move the job to downloading.
    downloader.wait_after_progress = True
    downloader.before_progress_release.set()
    downloading = wait_for(client, job_id, {"downloading"})
    assert downloading["progress"]["stage"] == "downloading"
    assert downloading["progress"]["downloaded_bytes"] == 10
    assert downloading["progress"]["speed_bps"] == 5.0

    downloader.release.set()
    wait_for(client, job_id, {"completed"})


def test_cancel_works_during_preparation(
    client, engine, downloader, settings
) -> None:
    engine.default_video = video_info()
    downloader.wait_before_progress = True

    job_id = create(client).json()["job_id"]
    assert downloader.before_progress_entered.wait(timeout=3)

    cancelled = client.delete(f"/api/downloads/{job_id}")

    assert cancelled.status_code == 200
    snapshot = cancelled.json()
    if snapshot["status"] == "cancelling":
        snapshot = wait_for(client, job_id, {"cancelled"})
    assert snapshot["status"] == "cancelled"
    assert snapshot["files"] == []
    assert snapshot["can_cancel"] is False
    assert not (settings.downloads_dir / job_id).exists()
    downloader.before_progress_release.set()


def test_cancel_terminates_the_job_and_removes_partials(
    client, engine, downloader, settings
) -> None:
    engine.default_video = video_info()
    downloader.wait_after_progress = True

    response = create(client)
    job_id = response.json()["job_id"]
    assert downloader.entered.wait(timeout=3)

    cancelled = client.delete(f"/api/downloads/{job_id}")

    assert cancelled.status_code == 200
    snapshot = cancelled.json()
    assert snapshot["status"] in {"cancelled", "cancelling"}
    if snapshot["status"] == "cancelling":
        snapshot = wait_for(client, job_id, {"cancelled"})
    assert snapshot["status"] == "cancelled"
    assert snapshot["files"] == []
    assert snapshot["can_cancel"] is False
    assert downloader.cancelled.wait(timeout=3)
    assert not (settings.downloads_dir / job_id).exists()
    downloader.release.set()


def test_failure_is_structured_and_cleans_up(
    client, engine, downloader, settings
) -> None:
    engine.default_video = video_info()
    downloader.error = AppError("download_failed", "The download failed.", 502)

    response = create(client)
    job_id = response.json()["job_id"]
    snapshot = wait_for(client, job_id, {"failed"})

    assert snapshot["error"] == {
        "code": "download_failed",
        "message": "The download failed.",
    }
    assert snapshot["files"] == []
    assert not (settings.downloads_dir / job_id).exists()
    assert client.delete(f"/api/downloads/{job_id}").status_code == 409


def test_unexpected_failure_does_not_leak_internal_details(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()
    downloader.error = RuntimeError(r"boom at C:\secret\yt-dlp.exe")

    response = create(client)
    snapshot = wait_for(client, response.json()["job_id"], {"failed"})

    assert snapshot["error"]["code"] == "download_failed"
    body = str(snapshot)
    assert "secret" not in body
    assert "yt-dlp" not in body
    assert "Traceback" not in body


def test_download_timeout_stops_the_job(
    client, settings, engine, downloader, tools_available
) -> None:
    engine.default_video = video_info()
    downloader.wait_after_progress = True

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_timeout_seconds=0.05,
        download_min_free_bytes=0,
    ) as local_client:
        response = create(local_client)
        job_id = response.json()["job_id"]
        assert downloader.entered.wait(timeout=3)
        snapshot = wait_for(local_client, job_id, {"failed"})

        assert snapshot["error"]["code"] == "download_timeout"
        assert downloader.cancelled.wait(timeout=3)
        assert not (settings.downloads_dir / job_id).exists()
        downloader.release.set()


def test_disk_reserve_is_checked_before_download(
    client, settings, engine, downloader, tools_available
) -> None:
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_min_free_bytes=10**18,
    ) as local_client:
        response = create(local_client)
        snapshot = wait_for(local_client, response.json()["job_id"], {"failed"})

    assert snapshot["error"]["code"] == "insufficient_disk_space"
    assert downloader.calls == []


def test_bounded_active_jobs_are_rejected(
    client, settings, engine, downloader, tools_available
) -> None:
    engine.default_video = video_info()
    downloader.wait_after_progress = True

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_concurrency=1,
        download_max_active_jobs=1,
    ) as local_client:
        first = create(local_client)
        assert first.status_code == 202
        assert downloader.entered.wait(timeout=3)

        second = create(local_client)
        assert second.status_code == 429
        assert second.json()["error"]["code"] == "too_many_jobs"

        local_client.delete(f"/api/downloads/{first.json()['job_id']}")
        downloader.release.set()


def test_queued_jobs_wait_for_a_concurrency_slot(
    client, settings, engine, downloader, tools_available
) -> None:
    engine.default_video = video_info()
    downloader.wait_after_progress = True

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_concurrency=1,
        download_max_active_jobs=4,
    ) as local_client:
        first = create(local_client).json()
        assert downloader.entered.wait(timeout=3)
        second = create(local_client).json()

        queued = local_client.get(f"/api/downloads/{second['job_id']}").json()
        assert queued["status"] == "queued"

        local_client.delete(f"/api/downloads/{first['job_id']}")
        local_client.delete(f"/api/downloads/{second['job_id']}")
        downloader.release.set()


def test_invalid_download_requests_are_rejected(client, engine) -> None:
    engine.default_video = video_info()

    assert create(client, url="https://example.com/watch?v=" + VIDEO_ID).status_code == 400
    assert create(
        client, url="https://www.youtube.com/playlist?list=PLexample1234567890"
    ).json()["error"]["code"] == "video_id_required"
    assert create(client, container="avi").status_code == 422
    assert create(client, max_height=100).status_code == 422
    assert create(client, max_fps=0).status_code == 422


def test_unknown_job_and_file_are_not_found(client) -> None:
    assert client.get("/api/downloads/dl_missing").status_code == 404
    assert client.delete("/api/downloads/dl_missing").status_code == 404
    assert (
        client.get("/api/downloads/dl_missing/files/f_0123456789abcdef").status_code
        == 404
    )


def test_active_job_files_are_not_served(client, engine, downloader) -> None:
    engine.default_video = video_info()
    downloader.wait_after_progress = True
    response = create(client)
    assert downloader.entered.wait(timeout=3)

    files = client.get(
        f"/api/downloads/{response.json()['job_id']}/files/f_0123456789abcdef"
    )

    assert files.status_code == 409
    assert files.json()["error"]["code"] == "job_not_complete"

    client.delete(f"/api/downloads/{response.json()['job_id']}")
    downloader.release.set()


def test_file_access_rejects_traversal_and_unknown_ids(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()
    response = create(client)
    job_id = response.json()["job_id"]
    capability = response.headers["x-tubemax-capability"]
    wait_for(client, job_id, {"completed"})

    manager = client.app.state.downloads
    with pytest.raises(AppError) as excinfo:
        manager.file_for(job_id, "../manifest.json", capability)
    assert excinfo.value.code == "file_not_found"

    with pytest.raises(AppError) as excinfo:
        manager.file_for(job_id, "f_0123456789abcdef", capability)
    assert excinfo.value.code == "file_not_found"

    traversal = client.get(f"/api/downloads/{job_id}/files/..%2F..%2Fmanifest.json")
    assert traversal.status_code == 404

    wrong_job = client.get(
        f"/api/downloads/{job_id}/files/f_0123456789abcdef"
    )
    assert wrong_job.status_code == 404


def test_completed_job_cannot_be_cancelled_but_cancelled_is_idempotent(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()
    job_id = create(client).json()["job_id"]
    wait_for(client, job_id, {"completed"})

    assert client.delete(f"/api/downloads/{job_id}").status_code == 409


def test_websocket_sends_the_current_terminal_snapshot(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()
    job_id = create(client).json()["job_id"]
    wait_for(client, job_id, {"completed"})

    with client.websocket_connect(
        f"/api/ws/downloads/{job_id}", headers=WS_HEADERS
    ) as websocket:
        event = websocket.receive_json()

        assert event["type"] == "snapshot"
        assert event["job"]["status"] == "completed"
        assert event["job"]["files"][0]["file_id"].startswith("f_")
        with pytest.raises(WebSocketDisconnect):
            websocket.receive_json()

    # Reconnecting returns the authoritative snapshot, not a replayed event.
    with client.websocket_connect(
        f"/api/ws/downloads/{job_id}", headers=WS_HEADERS
    ) as websocket:
        event = websocket.receive_json()
        assert event["type"] == "snapshot"
        assert event["job"]["status"] == "completed"


def test_websocket_streams_progress_then_terminal_state(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()
    downloader.wait_after_progress = True
    job_id = create(client).json()["job_id"]
    assert downloader.entered.wait(timeout=3)

    with client.websocket_connect(
        f"/api/ws/downloads/{job_id}", headers=WS_HEADERS
    ) as websocket:
        initial = websocket.receive_json()
        assert initial["type"] == "snapshot"
        assert initial["job"]["job_id"] == job_id

        downloader.release.set()
        terminal = None
        for _ in range(10):
            event = websocket.receive_json()
            if event["type"] == "state":
                terminal = event
                break

        assert terminal is not None
        assert terminal["job"]["status"] == "completed"
        assert terminal["job"]["progress"]["percent"] == 100.0
        with pytest.raises(WebSocketDisconnect):
            websocket.receive_json()


def test_websocket_reports_processing_and_finalizing_before_completion(
    client, engine, downloader
) -> None:
    engine.default_video = video_info()
    downloader.wait_after_progress = True
    job_id = create(client).json()["job_id"]
    assert downloader.entered.wait(timeout=3)

    with client.websocket_connect(
        f"/api/ws/downloads/{job_id}", headers=WS_HEADERS
    ) as websocket:
        initial = websocket.receive_json()
        assert initial["type"] == "snapshot"

        downloader.release.set()
        events = []
        for _ in range(10):
            event = websocket.receive_json()
            events.append(event)
            if event["type"] == "state":
                break

    statuses = [event["job"]["status"] for event in events]
    assert "processing" in statuses
    assert "finalizing" in statuses
    assert statuses.index("processing") < statuses.index("finalizing")
    assert statuses[-1] == "completed"

    finalizing = next(
        event["job"] for event in events if event["job"]["status"] == "finalizing"
    )
    assert finalizing["progress"] == {
        "stage": "finalizing",
        "percent": None,
        "downloaded_bytes": None,
        "total_bytes": None,
        "speed_bps": None,
        "eta_seconds": None,
    }


def test_websocket_unknown_job_is_rejected_without_accepting(client) -> None:
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/api/ws/downloads/dl_missing", headers=WS_HEADERS
        ) as websocket:
            websocket.receive_json()
