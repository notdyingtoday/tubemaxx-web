r"""Opt-in network integration test for a real playlist download.

Run with:
    $env:TUBEMAX_RUN_INTEGRATION = "1"
    .\.venv\Scripts\python.exe -m pytest tests/integration/test_real_playlist_download.py -v

The default playlist is a public three-part series with short episodes. Override
it with ``TUBEMAX_REAL_PLAYLIST_URL`` to use another public playlist. The test
downloads audio only so it stays small while still exercising enumeration,
bounded workers, per-item files, WebSocket snapshots, and the ZIP archive.

The default playlist has no unavailable entries, so mixed success/failure is
covered by the deterministic fake-backed suite. Point
``TUBEMAX_REAL_PLAYLIST_URL`` at a playlist with unavailable entries to exercise
that path against real media.
"""

import io
import os
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

pytestmark = pytest.mark.skipif(
    os.getenv("TUBEMAX_RUN_INTEGRATION") != "1",
    reason="Set TUBEMAX_RUN_INTEGRATION=1 to run network tests",
)

DEFAULT_PLAYLIST_URL = (
    "https://www.youtube.com/playlist?list=PL2soChwe1nxyTu1y07U_gCYWCTuqR_Lcj"
)
PLAYLIST_URL = os.getenv("TUBEMAX_REAL_PLAYLIST_URL", DEFAULT_PLAYLIST_URL)
USING_DEFAULT_PLAYLIST = "TUBEMAX_REAL_PLAYLIST_URL" not in os.environ


def wait_for_terminal(
    client: TestClient,
    job_id: str,
    *,
    timeout: float = 900,
    initial: dict | None = None,
) -> dict:
    """Poll the authoritative REST snapshot until the job is terminal."""
    latest = initial
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if latest is None or latest.get("status") not in {
            "completed",
            "failed",
            "cancelled",
        }:
            response = client.get(f"/api/downloads/{job_id}")
            assert response.status_code == 200, response.text
            latest = response.json()
        if latest["status"] in {"completed", "failed", "cancelled"}:
            return latest
        time.sleep(0.25)
    raise AssertionError(f"Playlist job did not finish in {timeout}s: {latest}")


def test_real_playlist_download_produces_items_and_zip(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        playlist_download_concurrency=2,
        playlist_download_timeout_seconds=900,
        websocket_allowed_origins=["http://testserver"],
    )
    app = create_app(settings)

    with TestClient(app) as client:
        response = client.post(
            "/api/downloads",
            json={
                "url": PLAYLIST_URL,
                "mode": "playlist",
                "kind": "audio",
                "container": "mp3",
                "audio_bitrate": 128,
                "convert": True,
            },
        )
        assert response.status_code == 202, response.text
        job_id = response.json()["job_id"]

        with client.websocket_connect(
            f"/api/ws/downloads/{job_id}",
            headers={"origin": "http://testserver"},
        ) as websocket:
            initial = websocket.receive_json()
            assert initial["type"] == "snapshot"
            assert initial["job"]["job_id"] == job_id
            assert initial["job"]["options"]["mode"] == "playlist"

            terminal = wait_for_terminal(
                client,
                job_id,
                timeout=settings.playlist_download_timeout_seconds,
                initial=initial["job"],
            )

            terminal_event = None
            if initial["job"]["status"] not in {"completed", "failed", "cancelled"}:
                for _ in range(20_000):
                    event = websocket.receive_json()
                    if event["type"] == "state":
                        terminal_event = event
                        break

        if terminal_event is not None:
            assert terminal_event["job"]["status"] == terminal["status"]
            assert (
                terminal_event["job"]["playlist"]["counts"]
                == terminal["playlist"]["counts"]
            )

        # A reconnect gets the authoritative terminal snapshot.
        with client.websocket_connect(
            f"/api/ws/downloads/{job_id}",
            headers={"origin": "http://testserver"},
        ) as websocket:
            reconnect = websocket.receive_json()
            assert reconnect["type"] == "snapshot"
            assert reconnect["job"]["status"] == terminal["status"]

        assert terminal["status"] == "completed", terminal.get("error")
        counts = terminal["playlist"]["counts"]
        assert counts["total"] >= 1
        assert counts["completed"] >= 1
        assert (
            counts["completed"] + counts["failed"] + counts["cancelled"]
            == counts["eligible"]
        )
        assert counts["eligible"] + counts["skipped"] == counts["total"]
        if USING_DEFAULT_PLAYLIST:
            assert 3 <= counts["total"] <= 5
            assert counts["eligible"] == counts["total"]

        items = terminal["items"]
        assert len(items) <= counts["total"]
        assert len(terminal["files"]) == counts["completed"]
        assert terminal["playlist"]["archive_available"] is True
        expected_partial = (
            counts["failed"] > 0
            or counts["skipped"] > 0
            or counts["cancelled"] > 0
        )
        assert terminal["playlist"]["archive_partial"] == expected_partial

        for item in items:
            if item["status"] == "completed":
                assert item["files"], item
                served = client.get(
                    f"/api/downloads/{job_id}/files/{item['files'][0]['file_id']}"
                )
                assert served.status_code == 200
                assert served.content
                assert len(served.content) == item["files"][0]["size_bytes"]
            elif item["status"] == "skipped":
                assert not item["files"]
            else:
                # A real public playlist can contain a transient or unavailable
                # item. The job must still finish and keep successful files.
                assert item["status"] == "failed", item
                assert item["error"]
                assert not item["files"]

        archive = client.get(f"/api/downloads/{job_id}/archive")
        assert archive.status_code == 200, archive.text
        assert archive.headers["content-type"].startswith("application/zip")
        assert int(archive.headers["x-tubemax-archive-files"]) == counts["completed"]
        assert archive.headers["x-tubemax-archive-partial"] == (
            "true" if expected_partial else "false"
        )

        with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
            members = zf.infolist()
            assert len(members) == counts["completed"]
            assert len({member.filename for member in members}) == len(members)
            for member in members:
                assert member.file_size > 0
                assert member.filename.endswith(".mp3")
                assert zf.read(member)
