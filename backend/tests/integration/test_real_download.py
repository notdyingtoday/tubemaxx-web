r"""Opt-in network integration test for a real single-video download.

Run with:
    $env:TUBEMAX_RUN_INTEGRATION = "1"
    .\.venv\Scripts\python.exe -m pytest tests/integration/test_real_download.py -v
"""

import asyncio
import json
import os
import shutil
import subprocess

import pytest

from app.config import Settings
from app.services.analysis import analyze_video
from app.services.download_executor import YtDlpFfmpegExecutor
from app.services.download_selection import select_video_plan
from app.services.ytdlp import YtDlpEngine

pytestmark = pytest.mark.skipif(
    os.getenv("TUBEMAX_RUN_INTEGRATION") != "1",
    reason="Set TUBEMAX_RUN_INTEGRATION=1 to run network tests",
)

VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def test_real_video_download_produces_playable_file(tmp_path) -> None:
    settings = Settings(_env_file=None)
    engine = YtDlpEngine(settings.ytdlp_path, timeout=settings.analysis_timeout_seconds)
    analysis = asyncio.run(
        analyze_video(engine, VIDEO_URL, ffmpeg_available=True)
    )

    capabilities = analysis.formats.capabilities.video
    assert capabilities.containers
    container = "mp4" if "mp4" in capabilities.containers else capabilities.containers[0]
    plan = select_video_plan(
        analysis,
        container=container,
        max_height=360,
        max_fps=None,
        ffmpeg_available=True,
    )

    executor = YtDlpFfmpegExecutor(
        settings.ytdlp_path,
        settings.ffmpeg_path,
        settings.ffprobe_path,
    )
    progress = []
    workspace = tmp_path / "download"
    result = asyncio.run(
        executor.execute(
            plan=plan,
            workspace=workspace,
            url=VIDEO_URL,
            title=analysis.title,
            duration_seconds=analysis.duration_seconds,
            on_progress=progress.append,
        )
    )

    assert result.path.is_file()
    assert result.path.stat().st_size > 0
    assert result.height and result.height <= 360
    assert any(item.downloaded_bytes is not None for item in progress)

    ffprobe = shutil.which(settings.ffprobe_path)
    if ffprobe is not None:
        completed = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,width,height,codec_name",
                "-of",
                "json",
                str(result.path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
            timeout=20,
        )
        streams = json.loads(completed.stdout)["streams"]
        video = next(stream for stream in streams if stream["codec_type"] == "video")
        assert video["width"] > 0
        assert video["height"] <= 360
