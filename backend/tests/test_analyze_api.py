"""Application-level tests for POST /api/analyze."""

from fastapi.testclient import TestClient

from app.config import Settings
from app.core.errors import AppError
from app.main import create_app
from app.services.tools import ToolStatus, ToolsStatus
from tests.factories import playlist_info, video_info

VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLexample1234567890"
VIDEO_ID = "dQw4w9WgXcQ"


def post_analyze(client: TestClient, url: str, mode: str = "video"):
    return client.post("/api/analyze", json={"url": url, "mode": mode})


def test_analyze_video_success(client, engine) -> None:
    engine.default_video = video_info()

    response = post_analyze(client, VIDEO_URL)

    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "video"
    assert payload["id"] == VIDEO_ID
    assert payload["title"] == "Example Video"
    assert payload["duration_seconds"] == 213
    assert payload["upload_date"] == "2009-10-25"
    assert payload["formats"]["video"]
    assert payload["formats"]["audio"]
    assert payload["formats"]["capabilities"]["video"]["max_height"] == 1080
    assert payload["formats"]["capabilities"]["audio"]["containers"] == ["mp3", "m4a", "flac"]
    assert payload["formats"]["capabilities"]["audio"]["mp3_bitrates"] == [320, 256, 192, 128]


def test_analyze_video_uses_canonical_url_without_playlist(client, engine) -> None:
    engine.default_video = video_info()

    post_analyze(
        client,
        f"https://youtu.be/{VIDEO_ID}?list=PLexample1234567890&t=30",
        mode="video",
    )

    assert engine.calls == [("video", f"https://www.youtube.com/watch?v={VIDEO_ID}")]


def test_analyze_video_reports_live_status(client, engine) -> None:
    engine.default_video = video_info(is_live=True, live_status="is_live")

    payload = post_analyze(client, VIDEO_URL).json()

    assert payload["is_live"] is True
    assert payload["live_status"] == "is_live"


def test_analyze_playlist_enumerates_entries(client, engine) -> None:
    engine.playlist_result = playlist_info()
    engine.video_results[f"https://www.youtube.com/watch?v=aaaaaaaaaaa"] = video_info(id="aaaaaaaaaaa")

    response = post_analyze(client, PLAYLIST_URL, mode="playlist")

    assert response.status_code == 200
    payload = response.json()
    assert payload["kind"] == "playlist"
    assert payload["entry_count"] == 42
    assert payload["returned_count"] == 3
    assert payload["truncated"] is True
    assert [entry["index"] for entry in payload["entries"]] == [1, 2, 3]
    assert payload["entries"][0]["title"] == "First Entry"
    assert payload["formats_source"] == "first_entry"
    assert payload["formats"]["capabilities"]["video"]["max_height"] == 1080


def test_analyze_playlist_passes_configured_limit(client, engine, settings) -> None:
    engine.playlist_result = playlist_info()
    engine.default_video = video_info()

    post_analyze(client, PLAYLIST_URL, mode="playlist")

    playlist_calls = [call for call in engine.calls if call[0] == "playlist"]
    assert playlist_calls == [
        ("playlist", f"https://www.youtube.com/playlist?list=PLexample1234567890", settings.playlist_entry_limit)
    ]


def test_analyze_playlist_survives_sample_failure(client, engine) -> None:
    engine.playlist_result = playlist_info()
    engine.video_error = AppError("video_unavailable", "This video is unavailable.", 404)

    response = post_analyze(client, PLAYLIST_URL, mode="playlist")

    assert response.status_code == 200
    payload = response.json()
    assert payload["formats"] is None
    assert payload["formats_source"] is None
    assert payload["formats_error"] == "video_unavailable"


def test_analyze_playlist_survives_sample_crash(client, engine) -> None:
    engine.playlist_result = playlist_info()
    engine.video_error = RuntimeError("unexpected crash")

    response = post_analyze(client, PLAYLIST_URL, mode="playlist")

    assert response.status_code == 200
    payload = response.json()
    assert payload["formats"] is None
    assert payload["formats_error"] == "analysis_failed"


def test_analyze_playlist_without_entries_is_rejected(client, engine) -> None:
    engine.playlist_result = playlist_info(entries=[])

    response = post_analyze(client, PLAYLIST_URL, mode="playlist")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "playlist_empty"


def test_analyze_video_returns_engine_error(client, engine) -> None:
    engine.video_error = AppError("video_unavailable", "This video is unavailable.", 404)

    response = post_analyze(client, VIDEO_URL)

    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "video_unavailable", "message": "This video is unavailable."}
    }


def test_analyze_rejects_unrelated_host(client, engine) -> None:
    response = post_analyze(client, "https://example.com/watch?v=" + VIDEO_ID)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unsupported_url"
    assert engine.calls == []


def test_analyze_rejects_invalid_url(client, engine) -> None:
    response = post_analyze(client, "javascript:alert(1)")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_url"
    assert engine.calls == []


def test_analyze_rejects_video_mode_on_playlist_url(client, engine) -> None:
    response = post_analyze(client, PLAYLIST_URL, mode="video")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "video_id_required"
    assert engine.calls == []


def test_analyze_rejects_playlist_mode_on_video_url(client, engine) -> None:
    response = post_analyze(client, VIDEO_URL, mode="playlist")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "playlist_id_required"
    assert engine.calls == []


def test_analyze_rejects_invalid_mode(client, engine) -> None:
    response = post_analyze(client, VIDEO_URL, mode="audio")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_analyze_rejects_missing_url(client, engine) -> None:
    response = client.post("/api/analyze", json={"mode": "video"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_unexpected_engine_failure_is_not_leaked(client, engine) -> None:
    engine.video_error = RuntimeError("boom at C:\\secret\\yt-dlp.exe")

    # Starlette re-raises unhandled errors under TestClient even after the
    # Exception handler has produced a response, so opt out of that behaviour.
    with TestClient(client.app, raise_server_exceptions=False) as leaking_client:
        response = post_analyze(leaking_client, VIDEO_URL)

    assert response.status_code == 500
    body = response.text
    assert response.json()["error"]["code"] == "internal_error"
    assert "secret" not in body
    assert "yt-dlp" not in body
    assert "Traceback" not in body


def test_analyze_response_does_not_leak_local_details(client, engine) -> None:
    engine.default_video = video_info()

    body = post_analyze(client, VIDEO_URL).text

    for leaked in ("C:\\", "/usr/", "yt-dlp", "PYTHONUTF8", ".exe"):
        assert leaked not in body


def test_analyze_marks_audio_conversion_unavailable_without_ffmpeg(settings, engine) -> None:
    tools = ToolsStatus(
        ytdlp=ToolStatus(available=True, version="1"),
        ffmpeg=ToolStatus(available=False, error="not_found"),
        ffprobe=ToolStatus(available=False, error="not_found"),
    )
    app = create_app(settings, tool_detector=lambda _: tools, media_engine=engine)
    engine.default_video = video_info()

    with TestClient(app) as local_client:
        payload = post_analyze(local_client, VIDEO_URL).json()

    assert payload["formats"]["capabilities"]["ffmpeg_available"] is False
    assert payload["formats"]["capabilities"]["audio"]["containers"] == []
    assert payload["formats"]["capabilities"]["video"]["containers"] == ["mp4", "webm"]


def test_analyze_uses_settings_injected_into_app(engine) -> None:
    settings = Settings(
        _env_file=None,
        environment="test",
        playlist_entry_limit=7,
    )
    tools = ToolsStatus(
        ytdlp=ToolStatus(available=True, version="1"),
        ffmpeg=ToolStatus(available=True, version="1"),
        ffprobe=ToolStatus(available=True, version="1"),
    )
    app = create_app(settings, tool_detector=lambda _: tools, media_engine=engine)
    engine.playlist_result = playlist_info()
    engine.default_video = video_info()

    with TestClient(app) as local_client:
        post_analyze(local_client, PLAYLIST_URL, mode="playlist")

    assert ("playlist", f"https://www.youtube.com/playlist?list=PLexample1234567890", 7) in engine.calls
