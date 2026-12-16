"""API and orchestration tests for playlist download jobs."""

from __future__ import annotations

import io
import json
import time
import zipfile
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.errors import AppError
from app.main import create_app
from tests.factories import playlist_info, video_info

PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLexample1234567890"
WS_HEADERS = {"origin": "http://testserver"}


def video_id(number: int) -> str:
    return f"vid{number:08d}"


def watch_url(identifier: str) -> str:
    return f"https://www.youtube.com/watch?v={identifier}"


def entry(number: int, *, live_status: str | None = None, title: str | None = None):
    identifier = video_id(number)
    payload = {
        "id": identifier,
        "title": title or f"Playlist Item {number}",
        "duration": 100 + number,
        "uploader": "Playlist Channel",
        "url": watch_url(identifier),
        "view_count": 1000 + number,
    }
    if live_status is not None:
        payload["live_status"] = live_status
    return payload


def configure_playlist(
    engine,
    entries: list[dict],
    *,
    count: int | None = None,
    title: str = "Example Playlist",
) -> None:
    engine.playlist_result = playlist_info(
        title=title,
        playlist_count=len(entries) if count is None else count,
        entries=entries,
    )
    for raw in entries:
        identifier = raw.get("id")
        if not isinstance(identifier, str):
            continue
        engine.video_results[watch_url(identifier)] = video_info(
            id=identifier,
            title=raw.get("title") or f"Video {identifier}",
            webpage_url=watch_url(identifier),
            duration=raw.get("duration"),
        )


def create_playlist(client: TestClient, **overrides):
    payload = {"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"}
    payload.update(overrides)
    return client.post("/api/downloads", json=payload)


def wait_for(
    client: TestClient,
    job_id: str,
    statuses: set[str],
    timeout: float = 5.0,
):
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


def wait_for_condition(client: TestClient, job_id: str, predicate, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    latest = None
    while time.monotonic() < deadline:
        latest = client.get(f"/api/downloads/{job_id}").json()
        if predicate(latest):
            return latest
        time.sleep(0.01)
    raise AssertionError(f"Condition was not met; latest={latest}")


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


def test_video_playlist_downloads_every_item_and_builds_archive(
    client, engine, downloader
) -> None:
    entries = [entry(1), entry(2), entry(3)]
    configure_playlist(engine, entries, title="Archive Playlist")
    for raw in entries:
        downloader.content_by_url[watch_url(raw["id"])] = f"bytes-{raw['id']}".encode()

    response = create_playlist(client)
    assert response.status_code == 202
    initial = response.json()
    assert initial["options"]["mode"] == "playlist"
    assert initial["options"]["kind"] == "video"

    snapshot = wait_for(client, initial["job_id"], {"completed"})
    playlist = snapshot["playlist"]
    assert playlist["title"] == "Archive Playlist"
    assert playlist["entry_count"] == 3
    assert playlist["counts"] == {
        "total": 3,
        "eligible": 3,
        "completed": 3,
        "active": 0,
        "pending": 0,
        "failed": 0,
        "skipped": 0,
        "cancelled": 0,
    }
    assert snapshot["progress"]["percent"] == 100.0
    assert snapshot["video"] is None
    assert snapshot["effective"] is None
    assert len(snapshot["files"]) == 3
    assert all(item["status"] == "completed" for item in snapshot["items"])
    assert [item["index"] for item in snapshot["items"]] == [1, 2, 3]
    assert all(item["files"][0]["file_id"].startswith("f_") for item in snapshot["items"])
    assert playlist["archive_available"] is True
    assert playlist["archive_partial"] is False

    archive_response = client.get(f"/api/downloads/{initial['job_id']}/archive")
    assert archive_response.status_code == 200
    assert archive_response.headers["content-type"] == "application/zip"
    assert archive_response.headers["x-tubemax-archive-files"] == "3"
    assert archive_response.headers["x-tubemax-archive-partial"] == "false"
    assert "attachment" in archive_response.headers["content-disposition"]

    with zipfile.ZipFile(io.BytesIO(archive_response.content)) as archive:
        names = archive.namelist()
        assert len(names) == 3
        actual = {archive.read(name) for name in names}
        assert actual == {f"bytes-{raw['id']}".encode() for raw in entries}


def test_playlist_audio_options_are_applied_to_each_item(
    client, engine, downloader
) -> None:
    configure_playlist(engine, [entry(1), entry(2)])

    response = create_playlist(
        client,
        kind="audio",
        container="mp3",
        audio_bitrate=128,
        convert=True,
    )
    snapshot = wait_for(client, response.json()["job_id"], {"completed"})

    assert snapshot["options"] == {
        "mode": "playlist",
        "kind": "audio",
        "container": "mp3",
        "max_height": None,
        "max_fps": None,
        "audio_bitrate": 128,
        "convert": True,
    }
    assert len(downloader.calls) == 2
    assert all(call["plan"].kind == "audio" for call in downloader.calls)
    assert all(call["plan"].bitrate_kbps == 128 for call in downloader.calls)
    assert all(item["effective"]["container"] == "mp3" for item in snapshot["items"])
    assert all(item["files"][0]["content_type"] == "audio/mpeg" for item in snapshot["items"])


def test_playlist_video_quality_options_are_applied(
    client, engine, downloader
) -> None:
    configure_playlist(engine, [entry(1), entry(2)])

    response = create_playlist(
        client,
        container="webm",
        max_height=720,
        max_fps=30,
    )
    snapshot = wait_for(client, response.json()["job_id"], {"completed"})

    assert snapshot["options"]["container"] == "webm"
    assert snapshot["options"]["max_height"] == 720
    assert snapshot["options"]["max_fps"] == 30
    assert all(call["plan"].kind == "video" for call in downloader.calls)
    assert all(call["plan"].container == "webm" for call in downloader.calls)
    assert all(call["plan"].video.height <= 720 for call in downloader.calls)


def test_playlist_isolates_failed_items_and_archives_partial_success(
    client, engine, downloader
) -> None:
    entries = [entry(1), entry(2), entry(3)]
    configure_playlist(engine, entries)
    downloader.error_by_url[watch_url(video_id(2))] = AppError(
        "video_unavailable", "This video is unavailable.", 404
    )

    snapshot = wait_for(client, create_playlist(client).json()["job_id"], {"completed"})

    assert snapshot["status"] == "completed"
    assert snapshot["error"] is None
    assert snapshot["playlist"]["counts"] == {
        "total": 3,
        "eligible": 3,
        "completed": 2,
        "active": 0,
        "pending": 0,
        "failed": 1,
        "skipped": 0,
        "cancelled": 0,
    }
    assert snapshot["items"][1]["status"] == "failed"
    assert snapshot["items"][1]["error"]["code"] == "video_unavailable"
    assert len(snapshot["files"]) == 2
    assert snapshot["playlist"]["archive_partial"] is True

    archive_response = client.get(f"/api/downloads/{snapshot['job_id']}/archive")
    assert archive_response.status_code == 200
    assert archive_response.headers["x-tubemax-archive-files"] == "2"
    assert archive_response.headers["x-tubemax-archive-partial"] == "true"


def test_playlist_fails_when_no_items_can_be_downloaded(
    client, engine, downloader, settings
) -> None:
    entries = [entry(1), entry(2)]
    configure_playlist(engine, entries)
    for raw in entries:
        downloader.error_by_url[watch_url(raw["id"])] = AppError(
            "download_failed", "The download failed.", 502
        )

    job_id = create_playlist(client).json()["job_id"]
    snapshot = wait_for(client, job_id, {"failed"})

    assert snapshot["error"]["code"] == "playlist_download_failed"
    assert snapshot["playlist"]["counts"]["failed"] == 2
    assert snapshot["files"] == []
    assert not (settings.downloads_dir / job_id).exists()
    assert client.get(f"/api/downloads/{job_id}/archive").status_code == 409


def test_playlist_bounds_worker_concurrency_and_reports_progress(
    client, engine, downloader
) -> None:
    entries = [entry(number) for number in range(1, 6)]
    configure_playlist(engine, entries)
    downloader.wait_after_progress = True

    job_id = create_playlist(client).json()["job_id"]
    snapshot = wait_for_condition(
        client,
        job_id,
        lambda job: job["playlist"]["counts"]["active"] == 2,
    )

    assert downloader.entered_count == 2
    assert downloader.max_active == 2
    assert snapshot["playlist"]["counts"]["pending"] == 3
    assert snapshot["playlist"]["current_item_index"] in {1, 2}
    assert snapshot["progress"]["percent"] == 4.0
    assert snapshot["progress"]["total_bytes"] is None

    downloader.release.set()
    completed = wait_for(client, job_id, {"completed"})
    assert downloader.max_active == 2
    assert len(downloader.calls) == 5
    assert len(completed["items"]) == 5
    assert all(item["status"] == "completed" for item in completed["items"])


def test_playlist_reports_invalid_and_live_entries_as_skipped(
    client, engine, downloader
) -> None:
    entries = [
        entry(1),
        {"title": "missing id"},
        entry(2, live_status="is_live"),
        entry(3),
    ]
    configure_playlist(engine, entries, count=4)

    snapshot = wait_for(client, create_playlist(client).json()["job_id"], {"completed"})

    counts = snapshot["playlist"]["counts"]
    assert counts["total"] == 4
    assert counts["skipped"] == 2
    assert counts["eligible"] == 2
    assert counts["completed"] == 2
    assert [item["status"] for item in snapshot["items"]] == [
        "completed",
        "skipped",
        "completed",
    ]
    assert snapshot["items"][1]["error"]["code"] == "live_unsupported"
    video_calls = [call for call in engine.calls if call[0] == "video"]
    assert {call[1] for call in video_calls} == {
        watch_url(video_id(1)),
        watch_url(video_id(3)),
    }


def test_playlist_cancellation_stops_pending_and_active_items(
    client, engine, downloader, settings
) -> None:
    configure_playlist(engine, [entry(number) for number in range(1, 5)])
    downloader.wait_after_progress = True

    job_id = create_playlist(client).json()["job_id"]
    wait_for_condition(
        client,
        job_id,
        lambda job: job["playlist"]["counts"]["active"] == 2,
    )

    cancelled = client.delete(f"/api/downloads/{job_id}")
    snapshot = cancelled.json()
    if snapshot["status"] == "cancelling":
        snapshot = wait_for(client, job_id, {"cancelled"})
    assert snapshot["status"] == "cancelled"
    assert snapshot["playlist"]["counts"]["cancelled"] == 4
    assert snapshot["files"] == []
    assert downloader.cancelled.wait(timeout=3)
    assert not (settings.downloads_dir / job_id).exists()
    downloader.release.set()


def test_cancelling_playlist_keeps_completed_files(
    settings, engine, downloader, tools_available
) -> None:
    entries = [entry(1), entry(2), entry(3)]
    configure_playlist(engine, entries)
    downloader.wait_urls.add(watch_url(video_id(2)))

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        playlist_download_concurrency=1,
    ) as client:
        job_id = create_playlist(client).json()["job_id"]
        try:
            wait_for_condition(
                client,
                job_id,
                lambda job: job["playlist"]["counts"]["completed"] == 1
                and job["playlist"]["counts"]["active"] == 1,
            )

            cancelled = client.delete(f"/api/downloads/{job_id}").json()
            downloader.release.set()
            if cancelled["status"] == "cancelling":
                cancelled = wait_for(client, job_id, {"cancelled"})

            assert cancelled["status"] == "cancelled"
            assert cancelled["playlist"]["counts"]["completed"] == 1
            assert cancelled["playlist"]["counts"]["cancelled"] == 2
            assert len(cancelled["files"]) == 1
            assert (settings.downloads_dir / job_id).exists()

            file = cancelled["files"][0]
            served = client.get(f"/api/downloads/{job_id}/files/{file['file_id']}")
            assert served.status_code == 200
            assert client.get(f"/api/downloads/{job_id}/archive").status_code == 409
        finally:
            downloader.release.set()


def test_oversized_playlist_is_rejected_clearly(
    client, engine, downloader, settings
) -> None:
    configure_playlist(engine, [entry(1), entry(2), entry(3)], count=600)

    job_id = create_playlist(client).json()["job_id"]
    snapshot = wait_for(client, job_id, {"failed"})

    assert snapshot["error"] == {
        "code": "playlist_too_large",
        "message": "This playlist has 600 items; downloads are limited to 500.",
    }
    assert snapshot["items"] == []
    assert downloader.calls == []
    assert not (settings.downloads_dir / job_id).exists()


def test_playlist_at_the_limit_is_allowed_and_probed_with_one_extra_entry(
    settings, engine, downloader, tools_available
) -> None:
    configure_playlist(engine, [entry(1), entry(2), entry(3)])

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        playlist_entry_limit=3,
    ) as local_client:
        job_id = create_playlist(local_client).json()["job_id"]
        snapshot = wait_for(local_client, job_id, {"completed"})

    assert snapshot["playlist"]["entry_count"] == 3
    playlist_calls = [call for call in engine.calls if call[0] == "playlist"]
    assert playlist_calls == [
        ("playlist", PLAYLIST_URL, 4)
    ]


def test_playlist_archive_uses_unique_safe_member_names(
    client, engine, downloader
) -> None:
    duplicate = entry(1, title="Same Title")
    configure_playlist(engine, [duplicate, duplicate])

    snapshot = wait_for(client, create_playlist(client).json()["job_id"], {"completed"})
    assert len(snapshot["files"]) == 2
    assert snapshot["files"][0]["display_name"] == snapshot["files"][1]["display_name"]

    response = client.get(f"/api/downloads/{snapshot['job_id']}/archive")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names)) == 2
        assert all("/" not in name and "\\" not in name for name in names)
        assert any(name.endswith(" (2).mp4") for name in names)


def test_archive_skips_unsafe_manifest_entries(
    client, engine, downloader, settings
) -> None:
    configure_playlist(engine, [entry(1)])
    snapshot = wait_for(client, create_playlist(client).json()["job_id"], {"completed"})
    job_id = snapshot["job_id"]
    manifest_path = settings.downloads_dir / job_id / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"].append(
        {
            "file_id": "f_0123456789abcdef",
            "stored_name": "../outside.mp4",
            "display_name": "../outside.mp4",
            "content_type": "video/mp4",
            "size_bytes": 10,
        }
    )
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    response = client.get(f"/api/downloads/{job_id}/archive")
    assert response.status_code == 200
    assert response.headers["x-tubemax-archive-files"] == "1"
    assert response.headers["x-tubemax-archive-skipped"] == "1"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert all(".." not in name for name in archive.namelist())


def test_archive_requires_a_completed_playlist_job(
    client, engine, downloader
) -> None:
    configure_playlist(engine, [entry(1)])
    downloader.wait_after_progress = True

    job_id = create_playlist(client).json()["job_id"]
    active = client.get(f"/api/downloads/{job_id}/archive")
    assert active.status_code == 409
    assert active.json()["error"]["code"] == "archive_unavailable"

    downloader.release.set()
    wait_for(client, job_id, {"completed"})

    engine.default_video = video_info()
    single = client.post(
        "/api/downloads",
        json={"url": watch_url(video_id(1)), "container": "mp4"},
    )
    single_id = single.json()["job_id"]
    wait_for(client, single_id, {"completed"})
    non_playlist = client.get(f"/api/downloads/{single_id}/archive")
    assert non_playlist.status_code == 409
    assert non_playlist.json()["error"]["code"] == "archive_unavailable"


def test_playlist_websocket_streams_initial_updates_and_terminal_state(
    client, engine, downloader
) -> None:
    configure_playlist(engine, [entry(1), entry(2)])
    downloader.wait_after_progress = True

    job_id = create_playlist(client).json()["job_id"]
    assert downloader.entered.wait(timeout=3)

    with client.websocket_connect(
        f"/api/ws/downloads/{job_id}", headers=WS_HEADERS
    ) as websocket:
        initial = websocket.receive_json()
        assert initial["type"] == "snapshot"
        assert initial["job"]["job_id"] == job_id
        assert initial["job"]["options"]["mode"] == "playlist"

        downloader.release.set()
        terminal = None
        for _ in range(40):
            event = websocket.receive_json()
            if event["type"] == "state":
                terminal = event
                break

        assert terminal is not None
        assert terminal["job"]["status"] == "completed"
        assert len(terminal["job"]["items"]) == 2
        assert len(terminal["job"]["files"]) == 2
        with pytest.raises(WebSocketDisconnect):
            websocket.receive_json()

    # A reconnect receives the authoritative terminal snapshot, not a replay.
    with client.websocket_connect(
        f"/api/ws/downloads/{job_id}", headers=WS_HEADERS
    ) as websocket:
        reconnect = websocket.receive_json()
        assert reconnect["type"] == "snapshot"
        assert reconnect["job"]["status"] == "completed"
        assert reconnect["job"]["playlist"]["counts"]["completed"] == 2


def test_archive_includes_multiple_large_files(
    client, engine, downloader
) -> None:
    entries = [entry(1), entry(2)]
    configure_playlist(engine, entries)
    for raw in entries:
        downloader.content_by_url[watch_url(raw["id"])] = b"x" * (2 * 1024 * 1024)

    snapshot = wait_for(client, create_playlist(client).json()["job_id"], {"completed"})
    response = client.get(f"/api/downloads/{snapshot['job_id']}/archive")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert len(archive.namelist()) == 2
        assert all(len(archive.read(name)) == 2 * 1024 * 1024 for name in archive.namelist())
