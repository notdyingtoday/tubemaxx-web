"""Command-building tests for the production download executor."""

import asyncio
from pathlib import Path

import pytest

from app.services.download_executor import YtDlpFfmpegExecutor
from app.services.download_progress import ProgressTracker
from app.services.download_selection import (
    AudioDownloadPlan,
    StreamPlan,
    VideoDownloadPlan,
)


def executor() -> YtDlpFfmpegExecutor:
    return YtDlpFfmpegExecutor("yt-dlp", "ffmpeg", "ffprobe")


def plan(action: str = "copy") -> VideoDownloadPlan:
    video = StreamPlan(
        format_id="137",
        ext="mp4",
        vcodec="avc1",
        acodec="none",
        width=1920,
        height=1080,
        fps=30,
        expected_bytes=100,
        has_audio=False,
    )
    audio = StreamPlan(
        format_id="140",
        ext="m4a",
        vcodec="none",
        acodec="mp4a",
        width=None,
        height=None,
        fps=None,
        expected_bytes=50,
        has_audio=True,
    )
    return VideoDownloadPlan(
        container="mp4",
        video=video,
        audio=audio,
        video_action="copy",
        audio_action="copy",
        expected_bytes=150,
        transcoded=action != "copy",
        requires_ffmpeg=True,
    )


def audio_plan(
    *,
    container: str = "mp3",
    bitrate_kbps: int | None = 128,
    convert: bool = True,
) -> AudioDownloadPlan:
    return AudioDownloadPlan(
        container=container,
        source=StreamPlan(
            format_id="140",
            ext="m4a",
            vcodec="none",
            acodec="mp4a",
            width=None,
            height=None,
            fps=None,
            expected_bytes=50,
            has_audio=True,
            abr_kbps=128,
        ),
        action="encode" if convert else "copy",
        bitrate_kbps=bitrate_kbps,
        expected_bytes=50,
        transcoded=convert,
        requires_ffmpeg=True,
    )


@pytest.mark.parametrize("bitrate", [128, 192, 256, 320])
def test_audio_conversion_command_uses_ytdlp_postprocessor(
    tmp_path: Path, bitrate: int
) -> None:
    args = executor().audio_args(
        "C:/tools/yt-dlp.exe",
        format_id="140",
        output_stem=tmp_path / "audio",
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        socket_timeout=15,
        container="mp3",
        bitrate_kbps=bitrate,
        convert=True,
    )

    assert args[0] == "C:/tools/yt-dlp.exe"
    assert args[args.index("-f") + 1] == "140"
    assert "-x" in args
    assert args[args.index("--audio-format") + 1] == "mp3"
    assert args[args.index("--audio-quality") + 1] == f"{bitrate}K"
    assert args[args.index("-o") + 1].endswith("audio.%(ext)s")
    assert "--no-playlist" in args
    assert (
        args[args.index("--extractor-args") + 1]
        == "youtube:player_client=default,-web_embedded"
    )
    assert args[-1] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def test_audio_copy_command_does_not_request_a_bitrate(tmp_path: Path) -> None:
    args = executor().audio_args(
        "yt-dlp",
        format_id="140",
        output_stem=tmp_path / "audio",
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        socket_timeout=15,
        container="m4a",
        bitrate_kbps=None,
        convert=False,
    )

    assert args[args.index("--audio-format") + 1] == "m4a"
    assert "--audio-quality" not in args


def test_audio_flac_command_has_no_bitrate(tmp_path: Path) -> None:
    args = executor().audio_args(
        "yt-dlp",
        format_id="251",
        output_stem=tmp_path / "audio",
        url=None,
        socket_timeout=15,
        container="flac",
        bitrate_kbps=None,
        convert=True,
    )

    assert args[args.index("--audio-format") + 1] == "flac"
    assert "--audio-quality" not in args
    assert args[args.index("-o") + 1].endswith("audio.%(ext)s")
    assert args[-1].endswith("audio.%(ext)s")


def test_audio_ffmpeg_encode_applies_the_requested_bitrate(tmp_path: Path) -> None:
    plan = audio_plan(container="m4a", bitrate_kbps=64, convert=True)

    args = executor().audio_ffmpeg_args(
        plan,
        tmp_path / "source.m4a",
        tmp_path / "output.m4a",
    )

    assert args[args.index("-map") + 1] == "0:a:0"
    assert "-vn" in args
    assert args[args.index("-protocol_whitelist") + 1] == "file"
    assert args.index("-protocol_whitelist") < args.index("-i")
    assert args[args.index("-c:a") + 1] == "aac"
    assert args[args.index("-b:a") + 1] == "64k"
    assert args[args.index("-movflags") + 1] == "+faststart"
    assert args[-1].endswith("output.m4a")


@pytest.mark.parametrize("bitrate", [128, 192, 256, 320])
def test_audio_ffmpeg_mp3_encode_applies_each_target(
    tmp_path: Path, bitrate: int
) -> None:
    plan = audio_plan(container="mp3", bitrate_kbps=bitrate, convert=True)

    args = executor().audio_ffmpeg_args(
        plan,
        tmp_path / "source.m4a",
        tmp_path / "output.mp3",
    )

    assert args[args.index("-c:a") + 1] == "libmp3lame"
    assert args[args.index("-b:a") + 1] == f"{bitrate}k"
    assert "-movflags" not in args
    assert args[-1].endswith("output.mp3")


def test_audio_ffmpeg_flac_encode_has_no_bitrate(tmp_path: Path) -> None:
    plan = audio_plan(container="flac", bitrate_kbps=None, convert=True)

    args = executor().audio_ffmpeg_args(
        plan,
        tmp_path / "source.m4a",
        tmp_path / "output.flac",
    )

    assert args[args.index("-c:a") + 1] == "flac"
    assert "-b:a" not in args
    assert args[-1].endswith("output.flac")


def test_download_command_is_shell_free_and_targets_one_format(tmp_path: Path) -> None:
    output = tmp_path / "source-video.mp4"

    args = executor().download_args(
        "C:/tools/yt-dlp.exe",
        format_id="137",
        output_path=output,
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        socket_timeout=15,
    )

    assert args[0] == "C:/tools/yt-dlp.exe"
    assert args[-1] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert args[args.index("-f") + 1] == "137"
    assert args[args.index("-o") + 1] == str(output)
    assert "--no-playlist" in args
    assert (
        args[args.index("--extractor-args") + 1]
        == "youtube:player_client=default,-web_embedded"
    )
    assert "--progress-template" in args
    assert "--force-overwrites" in args
    assert "--limit-rate" not in args


def test_download_command_includes_configured_rate_limit(tmp_path: Path) -> None:
    args = executor().download_args(
        "yt-dlp",
        format_id="137",
        output_path=tmp_path / "source-video.mp4",
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        socket_timeout=15,
        rate_limit="4M",
    )

    assert args.count("--limit-rate") == 1
    assert args[args.index("--limit-rate") + 1] == "4M"


def test_audio_command_includes_configured_rate_limit(tmp_path: Path) -> None:
    args = executor().audio_args(
        "yt-dlp",
        format_id="140",
        output_stem=tmp_path / "audio",
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        socket_timeout=15,
        container="mp3",
        bitrate_kbps=128,
        convert=True,
        rate_limit="4M",
    )

    assert args.count("--limit-rate") == 1
    assert args[args.index("--limit-rate") + 1] == "4M"


def test_audio_command_omits_rate_limit_when_not_configured(tmp_path: Path) -> None:
    args = executor().audio_args(
        "yt-dlp",
        format_id="140",
        output_stem=tmp_path / "audio",
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        socket_timeout=15,
        container="mp3",
        bitrate_kbps=128,
        convert=True,
    )

    assert "--limit-rate" not in args


def test_download_execution_passes_configured_rate_limit(
    tmp_path: Path, monkeypatch
) -> None:
    captured: list[str] = []
    output = tmp_path / "source-video.mp4"
    executor = YtDlpFfmpegExecutor(
        "yt-dlp",
        "ffmpeg",
        "ffprobe",
        rate_limit="3M",
    )

    async def fake_run(args, **kwargs) -> None:
        captured.extend(args)
        output.write_bytes(b"media")

    monkeypatch.setattr(
        "app.services.download_executor.shutil.which",
        lambda _: "/usr/bin/yt-dlp",
    )
    monkeypatch.setattr(executor, "_run_ytdlp", fake_run)

    asyncio.run(
        executor._download_stream(
            "137",
            output,
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            stream_index=0,
            tracker=ProgressTracker([10]),
            on_progress=lambda _: None,
        )
    )

    assert captured.count("--limit-rate") == 1
    assert captured[captured.index("--limit-rate") + 1] == "3M"


def test_ffmpeg_merge_command_maps_both_streams(tmp_path: Path) -> None:
    args = executor().ffmpeg_args(
        plan(),
        tmp_path / "video.mp4",
        tmp_path / "audio.m4a",
        tmp_path / "output.mp4",
    )

    assert args[args.index("-map") + 1] == "0:v:0"
    assert "1:a:0" in args
    assert args.count("-protocol_whitelist") == 2
    assert args[args.index("-protocol_whitelist") + 1] == "file"
    assert args.index("-protocol_whitelist") < args.index("-i")
    assert args[args.index("-c:v") + 1] == "copy"
    assert args[args.index("-c:a") + 1] == "copy"
    assert "-movflags" in args
    assert args[-1].endswith("output.mp4")


def test_ffprobe_command_is_restricted_to_local_files(tmp_path: Path) -> None:
    args = executor().probe_args(
        "C:/tools/ffprobe.exe",
        tmp_path / "output.mp4",
    )

    assert args[0] == "C:/tools/ffprobe.exe"
    assert args[args.index("-protocol_whitelist") + 1] == "file"
    assert args.index("-protocol_whitelist") < args.index("-show_entries")
    assert args[-1].endswith("output.mp4")


def test_ffmpeg_processing_marker_is_reported(tmp_path: Path) -> None:
    transcoded = plan(action="encode")
    args = executor().ffmpeg_args(
        VideoDownloadPlan(
            container=transcoded.container,
            video=transcoded.video,
            audio=transcoded.audio,
            video_action="encode",
            audio_action="encode",
            expected_bytes=transcoded.expected_bytes,
            transcoded=True,
            requires_ffmpeg=True,
        ),
        tmp_path / "video.webm",
        tmp_path / "audio.webm",
        tmp_path / "output.mp4",
    )

    assert args[args.index("-c:v") + 1] == "libx264"
    assert args[args.index("-c:a") + 1] == "aac"


def test_execute_video_reports_preparing_processing_and_finalizing(
    tmp_path: Path, monkeypatch
) -> None:
    download_executor = executor()
    events: list[tuple] = []

    def on_progress(progress) -> None:
        events.append(
            (
                "progress",
                progress.stage,
                progress.percent,
                progress.downloaded_bytes,
                progress.total_bytes,
                progress.speed_bps,
                progress.eta_seconds,
            )
        )

    async def fake_download_stream(
        format_id,
        output_path,
        *,
        url,
        stream_index,
        tracker,
        on_progress,
        on_processing=None,
    ) -> None:
        assert on_processing is not None
        events.append(("stream", format_id))
        output_path.write_bytes(b"stream")
        on_processing()

    async def fake_ffmpeg(plan, video_path, audio_path, output_path) -> None:
        events.append(("ffmpeg",))
        output_path.write_bytes(b"output")

    async def fake_probe(path):
        events.append(("probe",))
        return None

    monkeypatch.setattr(download_executor, "_download_stream", fake_download_stream)
    monkeypatch.setattr(download_executor, "_run_ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(download_executor, "_probe", fake_probe)

    result = asyncio.run(
        download_executor._execute_video(
            plan(),
            workspace=tmp_path,
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            duration_seconds=10,
            on_progress=on_progress,
        )
    )

    assert result.path == tmp_path / "output.mp4"
    assert events[0][0:2] == ("progress", "preparing")
    stream_positions = [i for i, event in enumerate(events) if event[0] == "stream"]
    assert len(stream_positions) == 2
    for position in stream_positions:
        assert events[position - 1][0:2] == ("progress", "preparing")

    ffmpeg_position = next(i for i, event in enumerate(events) if event[0] == "ffmpeg")
    probe_position = next(i for i, event in enumerate(events) if event[0] == "probe")
    assert ("progress", "processing") in [event[0:2] for event in events]
    assert events[ffmpeg_position - 1][0:2] == ("progress", "processing")
    assert events[probe_position - 1] == (
        "progress",
        "finalizing",
        None,
        None,
        None,
        None,
        None,
    )


def test_download_stream_does_not_replay_transfer_metrics_after_postprocessing(
    tmp_path: Path, monkeypatch
) -> None:
    download_executor = executor()
    output = tmp_path / "source-video.mp4"
    events = []

    async def fake_run(args, **kwargs) -> bool:
        output.write_bytes(b"media")
        return True

    monkeypatch.setattr(
        "app.services.download_executor.shutil.which",
        lambda _: "/usr/bin/yt-dlp",
    )
    monkeypatch.setattr(download_executor, "_run_ytdlp", fake_run)

    asyncio.run(
        download_executor._download_stream(
            "137",
            output,
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            stream_index=0,
            tracker=ProgressTracker([10]),
            on_progress=events.append,
            on_processing=lambda: None,
        )
    )

    assert [event.stage for event in events] == ["processing"]
    assert events[0].percent is None
    assert events[0].downloaded_bytes is None
    assert events[0].total_bytes is None
    assert events[0].speed_bps is None
    assert events[0].eta_seconds is None
