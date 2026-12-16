"""Real yt-dlp + FFmpeg download execution.

The executor downloads concrete source streams chosen from a fresh analysis,
then merges/remuxes/converts them with FFmpeg when necessary. It only reports
values that yt-dlp or FFprobe actually produced.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.core.errors import AppError
from app.models.download import DownloadProgress
from app.services.download_progress import (
    PROGRESS_MARKER,
    ProgressTracker,
    parse_progress_line,
)
from app.services.download_selection import (
    AudioDownloadPlan,
    DownloadPlan,
    VideoDownloadPlan,
)
from app.services.process import (
    subprocess_creation_flags,
    subprocess_environment,
    subprocess_session_kwargs,
    terminate_process_tree,
)
from app.services.tools import resolve_tool_executable
from app.services.ytdlp import YOUTUBE_EXTRACTOR_ARGS, classify_ytdlp_error

logger = logging.getLogger(__name__)

_FORMAT_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_EXTENSION = re.compile(r"^[a-z0-9]{1,8}$")
_STDERR_LIMIT = 256 * 1024
_POSTPROCESS_MARKERS = (
    "[ExtractAudio]",
    "[FixupM4a]",
    "[FixupM3u8]",
    "[Merger]",
)
_PROGRESS_TEMPLATE = (
    f"download:{PROGRESS_MARKER}"
    "|%(progress.status)s"
    "|%(progress.downloaded_bytes)s"
    "|%(progress.total_bytes)s"
    "|%(progress.total_bytes_estimate)s"
    "|%(progress.speed)s"
    "|%(progress.eta)s"
)

ProgressCallback = Callable[[DownloadProgress], None]


@dataclass(frozen=True)
class ProbeResult:
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    audio_bitrate_kbps: int | None = None
    channels: int | None = None
    sample_rate_hz: int | None = None
    duration_seconds: int | None = None


@dataclass(frozen=True)
class ExecutedDownload:
    """The produced file plus measured effective metadata."""

    path: Path
    width: int | None
    height: int | None
    fps: float | None
    video_codec: str | None
    audio_codec: str | None
    duration_seconds: int | None
    transcoded: bool
    audio_bitrate_kbps: int | None = None
    channels: int | None = None
    sample_rate_hz: int | None = None


class DownloadExecutor(Protocol):
    """Interface faked by ordinary tests; never touches the network."""

    async def execute(
        self,
        *,
        plan: DownloadPlan,
        workspace: Path,
        url: str,
        title: str,
        duration_seconds: int | None,
        on_progress: ProgressCallback,
    ) -> ExecutedDownload: ...


def _safe_extension(ext: str) -> str:
    value = (ext or "bin").lower().lstrip(".")
    if not _EXTENSION.match(value):
        return "bin"
    return value


def _fps_from_fraction(value: object) -> float | None:
    text = str(value or "").strip()
    if not text or text in {"0/0", "N/A"}:
        return None
    try:
        if "/" in text:
            numerator, denominator = text.split("/", 1)
            fps = float(numerator) / float(denominator)
        else:
            fps = float(text)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if fps <= 0:
        return None
    return round(fps, 3)


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text or not (text.isdigit() or (text.startswith("-") and text[1:].isdigit())):
            return None
        value = int(text)
    if not isinstance(value, (int, float)):
        return None
    number = int(value)
    return number if number >= 0 else None


def _as_bitrate_kbps(value: object) -> int | None:
    bps = _as_int(value)
    if bps is None or bps <= 0:
        return None
    return int(round(bps / 1000))


def _audio_codec_family(codec: str | None) -> str:
    return (codec or "").split(".", 1)[0].strip().lower().replace("-", "")


# yt-dlp's ExtractAudio post-processor does not re-encode when the source
# codec already matches the target container. That would silently ignore a
# requested audio bitrate, so those cases use explicit FFmpeg encoding instead.
_AUDIO_TARGET_CODECS = {
    "mp3": frozenset({"mp3"}),
    "m4a": frozenset({"mp4a", "aac"}),
    "flac": frozenset({"flac"}),
}


class YtDlpFfmpegExecutor:
    """Production executor using subprocesses only (never a shell)."""

    def __init__(
        self,
        ytdlp_path: str,
        ffmpeg_path: str,
        ffprobe_path: str,
        *,
        socket_timeout: float = 15.0,
        probe_timeout: float = 20.0,
        rate_limit: str | None = None,
    ) -> None:
        self._ytdlp_path = ytdlp_path
        self._ffmpeg_path = ffmpeg_path
        self._ffprobe_path = ffprobe_path
        self._socket_timeout = socket_timeout
        self._probe_timeout = probe_timeout
        self._rate_limit = rate_limit

    async def execute(
        self,
        *,
        plan: DownloadPlan,
        workspace: Path,
        url: str,
        title: str,
        duration_seconds: int | None,
        on_progress: ProgressCallback,
    ) -> ExecutedDownload:
        if plan.kind == "audio":
            return await self._execute_audio(
                plan,
                workspace=workspace,
                url=url,
                duration_seconds=duration_seconds,
                on_progress=on_progress,
            )
        return await self._execute_video(
            plan,
            workspace=workspace,
            url=url,
            duration_seconds=duration_seconds,
            on_progress=on_progress,
        )

    async def _execute_video(
        self,
        plan: VideoDownloadPlan,
        *,
        workspace: Path,
        url: str,
        duration_seconds: int | None,
        on_progress: ProgressCallback,
    ) -> ExecutedDownload:
        workspace.mkdir(parents=True, exist_ok=True)
        expected = [plan.video.expected_bytes]
        if plan.audio is not None:
            expected.append(plan.audio.expected_bytes)
        tracker = ProgressTracker(expected)

        video_path = workspace / f"source-video.{_safe_extension(plan.video.ext)}"
        on_progress(tracker.preparing_progress())
        await self._download_stream(
            plan.video.format_id,
            video_path,
            url=url,
            stream_index=0,
            tracker=tracker,
            on_progress=on_progress,
            on_processing=lambda: on_progress(tracker.processing_progress()),
        )

        audio_path: Path | None = None
        if plan.audio is not None:
            audio_path = workspace / f"source-audio.{_safe_extension(plan.audio.ext)}"
            on_progress(tracker.preparing_progress())
            await self._download_stream(
                plan.audio.format_id,
                audio_path,
                url=url,
                stream_index=1,
                tracker=tracker,
                on_progress=on_progress,
                on_processing=lambda: on_progress(tracker.processing_progress()),
            )

        output_path = workspace / f"output.{plan.container}"
        if plan.requires_ffmpeg:
            on_progress(tracker.processing_progress())
            await self._run_ffmpeg(plan, video_path, audio_path, output_path)
        else:
            shutil.move(str(video_path), str(output_path))

        if not output_path.is_file() or output_path.stat().st_size <= 0:
            raise AppError(
                "download_failed",
                "The downloaded file is empty or missing.",
                502,
            )

        on_progress(tracker.finalizing_progress())
        probe = await self._probe(output_path)
        if probe is not None:
            width = probe.width
            height = probe.height
            fps = probe.fps
            video_codec = probe.video_codec
            audio_codec = probe.audio_codec
            measured_duration = probe.duration_seconds
            audio_bitrate = probe.audio_bitrate_kbps
            channels = probe.channels
            sample_rate = probe.sample_rate_hz
        else:
            width = plan.video.width
            height = plan.video.height
            fps = plan.video.fps
            video_codec = plan.video.vcodec
            audio_codec = plan.audio.acodec if plan.audio is not None else plan.video.acodec
            measured_duration = duration_seconds
            audio_bitrate = plan.audio.abr_kbps if plan.audio is not None else plan.video.abr_kbps
            channels = None
            sample_rate = None

        return ExecutedDownload(
            path=output_path,
            width=width,
            height=height,
            fps=fps,
            video_codec=video_codec,
            audio_codec=audio_codec,
            duration_seconds=measured_duration or duration_seconds,
            transcoded=plan.transcoded,
            audio_bitrate_kbps=audio_bitrate,
            channels=channels,
            sample_rate_hz=sample_rate,
        )

    async def _execute_audio(
        self,
        plan: AudioDownloadPlan,
        *,
        workspace: Path,
        url: str,
        duration_seconds: int | None,
        on_progress: ProgressCallback,
    ) -> ExecutedDownload:
        """Download only an audio stream and post-process it when needed."""
        workspace.mkdir(parents=True, exist_ok=True)
        tracker = ProgressTracker([plan.source.expected_bytes])
        output_path = workspace / f"output.{plan.container}"

        source_codec = _audio_codec_family(plan.source.acodec)
        target_codecs = _AUDIO_TARGET_CODECS.get(plan.container, frozenset())
        must_encode_explicitly = plan.action == "encode" and source_codec in target_codecs

        if plan.action == "copy" and plan.source.ext == plan.container:
            # The source is already exactly the requested container. Download
            # the audio-only stream directly; no FFmpeg invocation is needed.
            on_progress(tracker.preparing_progress())
            await self._download_stream(
                plan.source.format_id,
                output_path,
                url=url,
                stream_index=0,
                tracker=tracker,
                on_progress=on_progress,
                on_processing=lambda: on_progress(tracker.processing_progress()),
            )
        elif must_encode_explicitly:
            # yt-dlp would copy an already-compatible codec and ignore the
            # requested bitrate. Download the audio-only source, then encode
            # it explicitly so the selected quality is actually applied.
            source_path = workspace / f"source.{_safe_extension(plan.source.ext)}"
            on_progress(tracker.preparing_progress())
            await self._download_stream(
                plan.source.format_id,
                source_path,
                url=url,
                stream_index=0,
                tracker=tracker,
                on_progress=on_progress,
                on_processing=lambda: on_progress(tracker.processing_progress()),
            )
            on_progress(tracker.processing_progress())
            await self._transcode_audio(plan, source_path, output_path)
        else:
            on_progress(tracker.preparing_progress())
            await self._download_audio_with_postprocessing(
                plan,
                workspace=workspace,
                url=url,
                output_path=output_path,
                tracker=tracker,
                on_progress=on_progress,
            )

        if not output_path.is_file() or output_path.stat().st_size <= 0:
            raise AppError(
                "download_failed",
                "The downloaded audio file is empty or missing.",
                502,
            )

        on_progress(tracker.finalizing_progress())
        probe = await self._probe(output_path)
        if probe is not None:
            audio_codec = probe.audio_codec
            audio_bitrate = probe.audio_bitrate_kbps
            channels = probe.channels
            sample_rate = probe.sample_rate_hz
            measured_duration = probe.duration_seconds
            allowed_codecs = _AUDIO_TARGET_CODECS.get(plan.container, frozenset())
            if _audio_codec_family(audio_codec) not in allowed_codecs:
                raise AppError(
                    "processing_failed",
                    "The produced audio codec does not match the requested format.",
                    502,
                )
        else:
            audio_codec = plan.source.acodec
            audio_bitrate = plan.bitrate_kbps or plan.source.abr_kbps
            channels = None
            sample_rate = None
            measured_duration = duration_seconds

        return ExecutedDownload(
            path=output_path,
            width=None,
            height=None,
            fps=None,
            video_codec=None,
            audio_codec=audio_codec,
            duration_seconds=measured_duration or duration_seconds,
            transcoded=plan.transcoded,
            audio_bitrate_kbps=audio_bitrate,
            channels=channels,
            sample_rate_hz=sample_rate,
        )

    async def _download_audio_with_postprocessing(
        self,
        plan: AudioDownloadPlan,
        *,
        workspace: Path,
        url: str,
        output_path: Path,
        tracker: ProgressTracker,
        on_progress: ProgressCallback,
    ) -> None:
        executable = resolve_tool_executable(self._ytdlp_path)
        if executable is None:
            raise AppError(
                "media_engine_unavailable",
                "The media engine is not available on the server.",
                503,
            )

        args = self.audio_args(
            executable,
            format_id=plan.source.format_id,
            output_stem=workspace / "audio",
            url=url,
            socket_timeout=self._socket_timeout,
            container=plan.container,
            bitrate_kbps=plan.bitrate_kbps,
            convert=plan.action == "encode",
            rate_limit=self._rate_limit,
        )
        await self._run_ytdlp(
            args,
            stream_index=0,
            tracker=tracker,
            on_progress=on_progress,
            on_processing=lambda: on_progress(tracker.processing_progress()),
        )

        expected = workspace / f"audio.{plan.container}"
        if expected.is_file():
            produced = expected
        else:
            candidates = [
                path
                for path in workspace.glob("audio.*")
                if path.is_file() and not path.name.endswith((".part", ".ytdl"))
            ]
            if len(candidates) != 1:
                raise AppError(
                    "download_failed",
                    "The converted audio file was not found.",
                    502,
                )
            produced = candidates[0]

        if produced != output_path:
            shutil.move(str(produced), str(output_path))

    async def _download_stream(
        self,
        format_id: str,
        output_path: Path,
        *,
        url: str,
        stream_index: int,
        tracker: ProgressTracker,
        on_progress: ProgressCallback,
        on_processing: Callable[[], None] | None = None,
    ) -> None:
        if not _FORMAT_ID.match(format_id):
            raise AppError("download_failed", "The selected media format is invalid.", 502)

        executable = resolve_tool_executable(self._ytdlp_path)
        if executable is None:
            raise AppError(
                "media_engine_unavailable",
                "The media engine is not available on the server.",
                503,
            )

        args = self.download_args(
            executable,
            format_id=format_id,
            output_path=output_path,
            url=url,
            socket_timeout=self._socket_timeout,
            rate_limit=self._rate_limit,
        )
        post_processed = await self._run_ytdlp(
            args,
            stream_index=stream_index,
            tracker=tracker,
            on_progress=on_progress,
            on_processing=on_processing,
        )

        if not output_path.is_file():
            # yt-dlp can normalize an extension in rare cases. Only accept a
            # non-partial sibling inside the workspace.
            siblings = [
                path
                for path in output_path.parent.glob(f"{output_path.stem}.*")
                if path.is_file() and not path.name.endswith((".part", ".ytdl"))
            ]
            if len(siblings) == 1:
                shutil.move(str(siblings[0]), str(output_path))
            else:
                raise AppError("download_failed", "The downloaded stream was not found.", 502)

        try:
            size = output_path.stat().st_size
        except OSError as exc:
            raise AppError("download_failed", "The downloaded stream was not found.", 502) from exc
        if size <= 0:
            raise AppError("download_failed", "The downloaded stream is empty.", 502)
        finished = tracker.finish_stream(stream_index, size)
        if post_processed:
            # The file is complete but yt-dlp has already moved into its own
            # post-processing phase. Do not republish transfer metrics.
            on_progress(tracker.processing_progress())
        else:
            on_progress(finished)

    @staticmethod
    def download_args(
        executable: str,
        *,
        format_id: str,
        output_path: Path,
        url: str | None,
        socket_timeout: float,
        rate_limit: str | None = None,
    ) -> list[str]:
        """Build a fixed, shell-free yt-dlp argument list (also used in tests)."""
        args = [
            executable,
            "--ignore-config",
            "--no-warnings",
            "--no-color",
            "--newline",
            "--progress",
            "--progress-delta",
            "0.3",
            "--progress-template",
            _PROGRESS_TEMPLATE,
            "--socket-timeout",
            str(socket_timeout),
            "--retries",
            "3",
            "--fragment-retries",
            "3",
            "--concurrent-fragments",
            "4",
            *YOUTUBE_EXTRACTOR_ARGS,
        ]
        if rate_limit is not None:
            args.extend(["--limit-rate", rate_limit])
        args.extend(
            [
                "--no-playlist",
                "--no-mtime",
                "--force-overwrites",
                "-f",
                format_id,
                "-o",
                str(output_path),
            ]
        )
        if url is not None:
            args.append(url)
        return args

    @staticmethod
    def audio_args(
        executable: str,
        *,
        format_id: str,
        output_stem: Path,
        url: str | None,
        socket_timeout: float,
        container: str,
        bitrate_kbps: int | None,
        convert: bool,
        rate_limit: str | None = None,
    ) -> list[str]:
        """Build a shell-free yt-dlp audio extraction/conversion command."""
        args = [
            executable,
            "--ignore-config",
            "--no-warnings",
            "--no-color",
            "--newline",
            "--progress",
            "--progress-delta",
            "0.3",
            "--progress-template",
            _PROGRESS_TEMPLATE,
            "--socket-timeout",
            str(socket_timeout),
            "--retries",
            "3",
            "--fragment-retries",
            "3",
            "--concurrent-fragments",
            "4",
            *YOUTUBE_EXTRACTOR_ARGS,
        ]
        if rate_limit is not None:
            args.extend(["--limit-rate", rate_limit])
        args.extend(
            [
                "--no-playlist",
                "--no-mtime",
                "--force-overwrites",
                "-f",
                format_id,
                "-x",
                "--audio-format",
                container,
            ]
        )
        if convert and container != "flac" and bitrate_kbps is not None:
            args.extend(["--audio-quality", f"{bitrate_kbps}K"])
        args.extend(["-o", f"{output_stem}.%(ext)s"])
        if url is not None:
            args.append(url)
        return args

    async def _run_ytdlp(
        self,
        args: list[str],
        *,
        stream_index: int,
        tracker: ProgressTracker,
        on_progress: ProgressCallback,
        on_processing: Callable[[], None] | None = None,
    ) -> bool:
        kwargs: dict[str, object] = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "env": subprocess_environment(),
            **subprocess_session_kwargs(),
        }
        flags = subprocess_creation_flags()
        if flags:
            kwargs["creationflags"] = flags

        try:
            process = await asyncio.create_subprocess_exec(*args, **kwargs)
        except OSError as exc:
            raise AppError("download_failed", "The download process could not be started.", 503) from exc

        stderr_chunks: list[str] = []
        stderr_size = 0
        processing_reported = False

        def report_processing(text: str) -> None:
            nonlocal processing_reported
            if processing_reported or on_processing is None:
                return
            if any(marker in text for marker in _POSTPROCESS_MARKERS):
                processing_reported = True
                on_processing()

        async def read_stderr() -> None:
            nonlocal stderr_size
            assert process.stderr is not None
            while True:
                raw = await process.stderr.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace")
                if stderr_size < _STDERR_LIMIT:
                    stderr_chunks.append(text)
                    stderr_size += len(text)
                report_processing(text)
                parsed = parse_progress_line(text)
                if parsed is not None and not processing_reported:
                    on_progress(tracker.update(stream_index, parsed))

        stderr_task = asyncio.create_task(read_stderr())
        try:
            assert process.stdout is not None
            while True:
                raw = await process.stdout.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace")
                report_processing(text)
                parsed = parse_progress_line(text)
                if parsed is not None and not processing_reported:
                    on_progress(tracker.update(stream_index, parsed))
            returncode = await process.wait()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stderr_task, timeout=5)
        except asyncio.CancelledError:
            await terminate_process_tree(process)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stderr_task, timeout=2)
            if not stderr_task.done():
                stderr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await stderr_task
            raise
        finally:
            if not stderr_task.done():
                stderr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await stderr_task

        stderr = "".join(stderr_chunks)
        if returncode != 0:
            logger.warning("yt-dlp download failed (%s): %s", returncode, stderr[-2000:])
            raise classify_ytdlp_error(
                stderr,
                default_code="download_failed",
                default_message="The download failed.",
                default_status=502,
            )
        return processing_reported

    def ffmpeg_args(
        self,
        plan: VideoDownloadPlan,
        video_path: Path,
        audio_path: Path | None,
        output_path: Path,
    ) -> list[str]:
        """Build an explicit FFmpeg merge/remux/convert command."""
        executable = resolve_tool_executable(self._ffmpeg_path)
        if executable is None:
            raise AppError(
                "ffmpeg_unavailable",
                "FFmpeg is required to produce this format but is not available.",
                503,
            )

        args = [
            executable,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            # Inputs are local yt-dlp outputs. Do not let a crafted media file
            # or playlist reference http/tcp/pipe/concat-style protocols.
            "-protocol_whitelist",
            "file",
            "-y",
            "-i",
            str(video_path),
        ]
        if audio_path is not None:
            args.extend(
                [
                    "-protocol_whitelist",
                    "file",
                    "-i",
                    str(audio_path),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                ]
            )
        else:
            args.extend(["-map", "0:v:0", "-map", "0:a:0?"])

        if plan.video_action == "copy":
            args.extend(["-c:v", "copy"])
        elif plan.container == "webm":
            args.extend(
                ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-deadline", "good", "-cpu-used", "4"]
            )
        else:
            args.extend(["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"])

        if plan.audio_action == "copy":
            args.extend(["-c:a", "copy"])
        elif plan.container == "webm":
            args.extend(["-c:a", "libopus", "-b:a", "160k"])
        else:
            args.extend(["-c:a", "aac", "-b:a", "192k"])

        args.extend(["-map_metadata", "0"])
        if plan.container == "mp4":
            args.extend(["-movflags", "+faststart"])
        args.append(str(output_path))
        return args

    def audio_ffmpeg_args(
        self,
        plan: AudioDownloadPlan,
        source_path: Path,
        output_path: Path,
    ) -> list[str]:
        """Build an explicit audio-only FFmpeg encode for exact bitrate control."""
        executable = resolve_tool_executable(self._ffmpeg_path)
        if executable is None:
            raise AppError(
                "ffmpeg_unavailable",
                "FFmpeg is required to produce this format but is not available.",
                503,
            )

        args = [
            executable,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "file",
            "-y",
            "-i",
            str(source_path),
            "-map",
            "0:a:0",
            "-vn",
        ]
        if plan.container == "mp3":
            args.extend(["-c:a", "libmp3lame"])
        elif plan.container == "m4a":
            args.extend(["-c:a", "aac"])
        elif plan.container == "flac":
            args.extend(["-c:a", "flac"])
        else:
            raise AppError(
                "invalid_container",
                "The requested audio container is not supported.",
                422,
            )

        if plan.container != "flac":
            if plan.bitrate_kbps is None:
                raise AppError(
                    "bitrate_unavailable",
                    "The requested audio bitrate could not be applied.",
                    422,
                )
            args.extend(["-b:a", f"{plan.bitrate_kbps}k"])

        args.extend(["-map_metadata", "0"])
        if plan.container == "m4a":
            args.extend(["-movflags", "+faststart"])
        args.append(str(output_path))
        return args

    async def _run_ffmpeg(
        self,
        plan: VideoDownloadPlan,
        video_path: Path,
        audio_path: Path | None,
        output_path: Path,
    ) -> None:
        args = self.ffmpeg_args(plan, video_path, audio_path, output_path)
        await self._run_ffmpeg_command(args)

    async def _transcode_audio(
        self,
        plan: AudioDownloadPlan,
        source_path: Path,
        output_path: Path,
    ) -> None:
        args = self.audio_ffmpeg_args(plan, source_path, output_path)
        await self._run_ffmpeg_command(args)

    async def _run_ffmpeg_command(self, args: list[str]) -> None:
        kwargs: dict[str, object] = {
            "stdout": asyncio.subprocess.DEVNULL,
            "stderr": asyncio.subprocess.PIPE,
            "env": subprocess_environment(),
            **subprocess_session_kwargs(),
        }
        flags = subprocess_creation_flags()
        if flags:
            kwargs["creationflags"] = flags

        try:
            process = await asyncio.create_subprocess_exec(*args, **kwargs)
        except OSError as exc:
            raise AppError("processing_failed", "FFmpeg could not be started.", 503) from exc

        try:
            _, stderr = await process.communicate()
        except asyncio.CancelledError:
            await terminate_process_tree(process)
            raise

        if process.returncode != 0:
            logger.warning(
                "FFmpeg processing failed (%s): %s",
                process.returncode,
                stderr.decode("utf-8", errors="replace")[-2000:],
            )
            raise AppError(
                "processing_failed",
                "The downloaded media could not be processed.",
                502,
            )

    @staticmethod
    def probe_args(executable: str, path: Path) -> list[str]:
        """Build a local-file-only FFprobe command."""
        return [
            executable,
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-show_entries",
            "format=duration,bit_rate:stream=codec_type,codec_name,width,height,avg_frame_rate,bit_rate,channels,sample_rate",
            "-of",
            "json",
            str(path),
        ]

    async def _probe(self, path: Path) -> ProbeResult | None:
        executable = resolve_tool_executable(self._ffprobe_path)
        if executable is None:
            return None

        args = self.probe_args(executable, path)
        kwargs: dict[str, object] = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "env": subprocess_environment(),
            **subprocess_session_kwargs(),
        }
        flags = subprocess_creation_flags()
        if flags:
            kwargs["creationflags"] = flags

        try:
            process = await asyncio.create_subprocess_exec(*args, **kwargs)
        except OSError:
            return None

        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=self._probe_timeout)
        except asyncio.TimeoutError:
            await terminate_process_tree(process)
            return None
        except asyncio.CancelledError:
            await terminate_process_tree(process)
            raise

        if process.returncode != 0:
            logger.info(
                "FFprobe could not inspect the result: %s",
                stderr.decode("utf-8", errors="replace")[-500:],
            )
            return None

        try:
            payload = json.loads(stdout.decode("utf-8", errors="replace"))
            streams = payload.get("streams")
            if not isinstance(streams, list):
                return None
            video = next(
                (item for item in streams if isinstance(item, dict) and item.get("codec_type") == "video"),
                None,
            )
            audio = next(
                (item for item in streams if isinstance(item, dict) and item.get("codec_type") == "audio"),
                None,
            )
            duration = None
            format_bitrate = None
            format_info = payload.get("format")
            if isinstance(format_info, dict):
                raw_duration = format_info.get("duration")
                if isinstance(raw_duration, (int, float)):
                    duration = int(round(raw_duration))
                format_bitrate = _as_bitrate_kbps(format_info.get("bit_rate"))
        except (json.JSONDecodeError, TypeError, ValueError):
            return None

        audio_bitrate = (
            _as_bitrate_kbps(audio.get("bit_rate")) if audio else None
        ) or format_bitrate

        return ProbeResult(
            width=_as_int(video.get("width")) if video else None,
            height=_as_int(video.get("height")) if video else None,
            fps=_fps_from_fraction(video.get("avg_frame_rate")) if video else None,
            video_codec=str(video.get("codec_name")) if video and video.get("codec_name") else None,
            audio_codec=str(audio.get("codec_name")) if audio and audio.get("codec_name") else None,
            audio_bitrate_kbps=audio_bitrate,
            channels=_as_int(audio.get("channels")) if audio else None,
            sample_rate_hz=_as_int(audio.get("sample_rate")) if audio else None,
            duration_seconds=duration,
        )
