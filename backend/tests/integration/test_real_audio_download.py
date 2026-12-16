r"""Opt-in network integration test for real audio-only downloads.

Run with:
    $env:TUBEMAX_RUN_INTEGRATION = "1"
    .\.venv\Scripts\python.exe -m pytest tests/integration/test_real_audio_download.py -v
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
from app.services.download_selection import select_audio_plan
from app.services.ytdlp import YtDlpEngine

pytestmark = pytest.mark.skipif(
    os.getenv("TUBEMAX_RUN_INTEGRATION") != "1",
    reason="Set TUBEMAX_RUN_INTEGRATION=1 to run network tests",
)

VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def probe(path) -> list[dict]:
    settings = Settings(_env_file=None)
    ffprobe = shutil.which(settings.ffprobe_path)
    if ffprobe is None:
        pytest.skip("ffprobe is not installed")

    completed = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,bit_rate,channels,sample_rate:format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        timeout=20,
    )
    return json.loads(completed.stdout)["streams"]


def test_real_audio_downloads_produce_playable_audio_only_files(tmp_path) -> None:
    settings = Settings(_env_file=None)
    engine = YtDlpEngine(settings.ytdlp_path, timeout=settings.analysis_timeout_seconds)
    analysis = asyncio.run(analyze_video(engine, VIDEO_URL, ffmpeg_available=True))

    assert analysis.formats.audio
    capabilities = analysis.formats.capabilities.audio
    assert capabilities.containers

    executor = YtDlpFfmpegExecutor(
        settings.ytdlp_path,
        settings.ffmpeg_path,
        settings.ffprobe_path,
    )

    cases = [
        ("mp3", 128, True, "mp3", True),
        ("mp3", 192, True, "mp3", True),
        ("mp3", 256, True, "mp3", True),
        ("mp3", 320, True, "mp3", True),
        ("m4a", None, False, "aac", False),
        ("m4a", 64, True, "aac", True),
        ("flac", None, True, "flac", True),
    ]

    for container, bitrate, convert, expected_codec, expected_transcode in cases:
        if container not in capabilities.containers:
            pytest.skip(f"{container} output is not available for this source")

        plan = select_audio_plan(
            analysis,
            container=container,
            bitrate_kbps=bitrate,
            convert=convert,
            ffmpeg_available=True,
        )
        progress = []
        workspace = tmp_path / f"{container}-{bitrate}-{convert}"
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
        assert result.path.suffix == f".{container}"
        assert result.transcoded is expected_transcode
        assert any(item.downloaded_bytes is not None for item in progress)

        streams = probe(result.path)
        assert len(streams) == 1
        audio = streams[0]
        assert audio["codec_type"] == "audio"
        assert audio["codec_name"] == expected_codec
        assert int(audio.get("channels") or 0) > 0
        assert int(audio.get("sample_rate") or 0) > 0

        if bitrate is not None:
            assert result.audio_bitrate_kbps is not None
            assert abs(result.audio_bitrate_kbps - bitrate) <= 8
        if container == "m4a":
            # Copy mode must not have re-encoded the AAC source.
            assert result.audio_codec == "aac"

    # Force the explicit-FFmpeg fallback: an AAC-only analysis would make
    # yt-dlp's ExtractAudio post-processor copy the codec and ignore a lower
    # requested bitrate.
    aac_source = next(
        format_info
        for format_info in analysis.formats.audio
        if (format_info.acodec or "").startswith(("mp4a", "aac"))
    )
    aac_only = analysis.model_copy(
        update={
            "formats": analysis.formats.model_copy(
                update={"audio": [aac_source]}
            )
        }
    )
    plan = select_audio_plan(
        aac_only,
        container="m4a",
        bitrate_kbps=64,
        convert=True,
        ffmpeg_available=True,
    )
    assert plan.action == "encode"
    assert plan.source.format_id == aac_source.format_id

    result = asyncio.run(
        executor.execute(
            plan=plan,
            workspace=tmp_path / "m4a-aac-forced",
            url=VIDEO_URL,
            title=analysis.title,
            duration_seconds=analysis.duration_seconds,
            on_progress=lambda _: None,
        )
    )
    assert result.transcoded is True
    assert result.audio_codec == "aac"
    assert result.audio_bitrate_kbps is not None
    assert abs(result.audio_bitrate_kbps - 64) <= 8
