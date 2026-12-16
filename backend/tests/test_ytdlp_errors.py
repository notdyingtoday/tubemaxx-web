"""Tests for yt-dlp error classification and the subprocess wrapper."""

import asyncio
import json

import pytest

from app.core.errors import AppError
from app.services.ytdlp import YtDlpEngine, classify_ytdlp_error


@pytest.mark.parametrize(
    ("stderr", "code"),
    [
        ("ERROR: [youtube] x: Private video. Sign in if you've been granted access", "private_video"),
        ("ERROR: [youtube] x: Sign in to confirm your age", "age_restricted"),
        ("ERROR: [youtube] x: This video is unavailable", "video_unavailable"),
        ("ERROR: [youtube] x: Video unavailable", "video_unavailable"),
        ("ERROR: [youtube] x: This video has been removed", "video_removed"),
        ("ERROR: [youtube] x: members-only content", "members_only"),
        ("ERROR: [youtube] x: This video is available to this channel's members", "members_only"),
        ("ERROR: [youtube] x: This video requires payment to watch", "premium_only"),
        ("ERROR: [youtube] x: This video is DRM protected", "drm_protected"),
        ("ERROR: [youtube:tab] PLx: The playlist does not exist", "playlist_not_found"),
        ("ERROR: Sign in to confirm you're not a bot", "bot_check"),
        ("ERROR: Sign in to confirm you\u2019re not a bot", "bot_check"),
        ("ERROR: HTTP Error 429: Too Many Requests", "rate_limited"),
        ("ERROR: Unable to download webpage: connection refused", "network_error"),
        ("ERROR: The read operation timed out", "network_error"),
        ("ERROR: No video formats found", "no_formats"),
        ("ERROR: Unsupported URL: https://example.com", "unsupported_url"),
        ("ERROR: This live event will begin in 2 hours", "live_upcoming"),
        ("ERROR: something entirely unexpected", "analysis_failed"),
        ("", "analysis_failed"),
    ],
)
def test_error_classification(stderr: str, code: str) -> None:
    assert classify_ytdlp_error(stderr).code == code


def test_classification_does_not_expose_stderr_in_message() -> None:
    error = classify_ytdlp_error("ERROR: /home/user/secret/yt-dlp failed at C:\\Tools")

    assert "secret" not in error.message
    assert "C:\\Tools" not in error.message


def test_missing_executable_raises_media_engine_unavailable(monkeypatch) -> None:
    monkeypatch.setattr("app.services.ytdlp.resolve_tool_executable", lambda _: None)
    engine = YtDlpEngine("yt-dlp", timeout=1)

    with pytest.raises(AppError) as excinfo:
        asyncio.run(engine.video_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))

    assert excinfo.value.code == "media_engine_unavailable"
    assert excinfo.value.status_code == 503


class FakeProcess:
    def __init__(self, *, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0):
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode
        self.killed = False

    async def communicate(self):
        return self._stdout, self._stderr

    def kill(self):
        self.killed = True

    async def wait(self):
        return self.returncode


def _patch_process(monkeypatch, process: FakeProcess) -> None:
    monkeypatch.setattr("app.services.ytdlp.resolve_tool_executable", lambda _: "/usr/bin/yt-dlp")

    async def fake_exec(*args, **kwargs):
        return process

    monkeypatch.setattr("app.services.ytdlp.asyncio.create_subprocess_exec", fake_exec)


def test_successful_json_is_parsed(monkeypatch) -> None:
    payload = {"id": "abc", "title": "ok"}
    _patch_process(monkeypatch, FakeProcess(stdout=json.dumps(payload).encode("utf-8")))
    engine = YtDlpEngine("yt-dlp", timeout=5)

    result = asyncio.run(engine.video_info("https://www.youtube.com/watch?v=abc"))

    assert result == payload


def test_non_zero_exit_is_classified(monkeypatch) -> None:
    _patch_process(
        monkeypatch,
        FakeProcess(stderr=b"ERROR: [youtube] x: This video is unavailable", returncode=1),
    )
    engine = YtDlpEngine("yt-dlp", timeout=5)

    with pytest.raises(AppError) as excinfo:
        asyncio.run(engine.video_info("https://www.youtube.com/watch?v=abc"))

    assert excinfo.value.code == "video_unavailable"


def test_invalid_json_is_reported_as_analysis_failed(monkeypatch) -> None:
    _patch_process(monkeypatch, FakeProcess(stdout=b"not json"))
    engine = YtDlpEngine("yt-dlp", timeout=5)

    with pytest.raises(AppError) as excinfo:
        asyncio.run(engine.video_info("https://www.youtube.com/watch?v=abc"))

    assert excinfo.value.code == "analysis_failed"


def test_timeout_kills_the_process(monkeypatch) -> None:
    process = FakeProcess(stdout=b"{}")
    _patch_process(monkeypatch, process)

    async def fake_wait_for(coro, timeout):
        coro.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr("app.services.ytdlp.asyncio.wait_for", fake_wait_for)
    engine = YtDlpEngine("yt-dlp", timeout=1)

    with pytest.raises(AppError) as excinfo:
        asyncio.run(engine.video_info("https://www.youtube.com/watch?v=abc"))

    assert excinfo.value.code == "analysis_timeout"
    assert excinfo.value.status_code == 504
    assert process.killed is True


def test_playlist_command_is_bounded(monkeypatch) -> None:
    captured: dict = {}

    async def fake_exec(*args, **kwargs):
        captured["args"] = args
        return FakeProcess(stdout=b'{"entries": []}')

    monkeypatch.setattr("app.services.ytdlp.resolve_tool_executable", lambda _: "/usr/bin/yt-dlp")
    monkeypatch.setattr("app.services.ytdlp.asyncio.create_subprocess_exec", fake_exec)
    engine = YtDlpEngine("yt-dlp", timeout=5)

    asyncio.run(engine.playlist_info("https://www.youtube.com/playlist?list=PLx", limit=25))

    args = captured["args"]
    assert "--flat-playlist" in args
    assert "--playlist-end" in args
    assert args[args.index("--playlist-end") + 1] == "25"


def test_video_command_disables_playlist(monkeypatch) -> None:
    captured: dict = {}

    async def fake_exec(*args, **kwargs):
        captured["args"] = args
        return FakeProcess(stdout=b"{}")

    monkeypatch.setattr("app.services.ytdlp.resolve_tool_executable", lambda _: "/usr/bin/yt-dlp")
    monkeypatch.setattr("app.services.ytdlp.asyncio.create_subprocess_exec", fake_exec)
    engine = YtDlpEngine("yt-dlp", timeout=5)

    asyncio.run(engine.video_info("https://www.youtube.com/watch?v=abc"))

    assert "--no-playlist" in captured["args"]
    assert (
        captured["args"][captured["args"].index("--extractor-args") + 1]
        == "youtube:player_client=default,-web_embedded"
    )
