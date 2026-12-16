r"""Opt-in network integration tests for the real yt-dlp engine.

Run with:
    $env:TUBEMAX_RUN_INTEGRATION = "1"
    .\.venv\Scripts\python.exe -m pytest tests/integration -v
"""

import asyncio
import os

import pytest

from app.config import Settings
from app.services.analysis import analyze_playlist, analyze_video
from app.services.ytdlp import YtDlpEngine

pytestmark = pytest.mark.skipif(
    os.getenv("TUBEMAX_RUN_INTEGRATION") != "1",
    reason="Set TUBEMAX_RUN_INTEGRATION=1 to run network tests",
)

VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLFgquLnL59alCl_2TQvOiD5Vgm1hCaGSI"


def make_engine() -> YtDlpEngine:
    settings = Settings(_env_file=None)
    return YtDlpEngine(
        settings.ytdlp_path,
        timeout=settings.analysis_timeout_seconds,
        playlist_timeout=settings.playlist_timeout_seconds,
    )


def test_real_video_analysis() -> None:
    analysis = asyncio.run(analyze_video(make_engine(), VIDEO_URL, ffmpeg_available=True))

    assert analysis.id == "dQw4w9WgXcQ"
    assert analysis.title
    assert analysis.duration_seconds and analysis.duration_seconds > 0
    assert analysis.formats.video
    assert analysis.formats.audio
    assert analysis.formats.capabilities.video.max_height >= 720


def test_real_playlist_analysis() -> None:
    analysis = asyncio.run(
        analyze_playlist(make_engine(), PLAYLIST_URL, limit=3, ffmpeg_available=True)
    )

    assert analysis.title
    assert analysis.returned_count == 3
    assert analysis.entry_count and analysis.entry_count > 3
    assert all(entry.title for entry in analysis.entries)
