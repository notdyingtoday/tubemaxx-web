"""In-memory media engine and download executor; never spawns processes."""

import asyncio
import threading
from pathlib import Path
from typing import Any

from app.core.errors import AppError
from app.models.download import DownloadProgress
from app.services.download_executor import ExecutedDownload


class FakeMediaEngine:
    """A configurable stand-in for :class:`app.services.ytdlp.YtDlpEngine`."""

    def __init__(self) -> None:
        self.video_results: dict[str, dict[str, Any]] = {}
        self.default_video: dict[str, Any] | None = None
        self.playlist_result: dict[str, Any] | None = None
        self.video_error: AppError | None = None
        self.playlist_error: AppError | None = None
        self.calls: list[tuple] = []
        self.wait_video = False
        self.video_entered = threading.Event()
        self.video_release = threading.Event()

    async def video_info(self, url: str) -> dict[str, Any]:
        self.calls.append(("video", url))
        self.video_entered.set()
        if self.wait_video:
            await asyncio.to_thread(self.video_release.wait)
        if self.video_error is not None:
            raise self.video_error
        if url in self.video_results:
            return self.video_results[url]
        if self.default_video is not None:
            return self.default_video
        raise AssertionError(f"Unexpected video_info call: {url}")

    async def playlist_info(self, url: str, *, limit: int) -> dict[str, Any]:
        self.calls.append(("playlist", url, limit))
        if self.playlist_error is not None:
            raise self.playlist_error
        if self.playlist_result is None:
            raise AssertionError(f"Unexpected playlist_info call: {url}")
        return self.playlist_result


class FakeDownloadExecutor:
    """Configurable in-memory executor used by API and job tests."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.cancelled = threading.Event()
        self.wait_before_progress = False
        self.before_progress_entered = threading.Event()
        self.before_progress_release = threading.Event()
        self.wait_after_progress = False
        self.wait_urls: set[str] = set()
        self.error: Exception | None = None
        self.error_by_url: dict[str, Exception] = {}
        self.content = b"fake-video-file"
        self.content_by_url: dict[str, bytes] = {}
        self.width = 1280
        self.height = 720
        self.fps = 30.0
        self.video_codec = "h264"
        self.audio_codec = "aac"
        self.audio_bitrate_kbps = 128
        self.channels = 2
        self.sample_rate_hz = 44100
        self.active = 0
        self.max_active = 0
        self.entered_count = 0
        self._counter_lock = threading.Lock()

    async def execute(
        self,
        *,
        plan,
        workspace: Path,
        url: str,
        title: str,
        duration_seconds: int | None,
        on_progress,
    ) -> ExecutedDownload:
        with self._counter_lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.entered_count += 1
        self.calls.append(
            {
                "plan": plan,
                "workspace": workspace,
                "url": url,
                "title": title,
                "duration_seconds": duration_seconds,
            }
        )
        try:
            if self.wait_before_progress:
                self.before_progress_entered.set()
                await asyncio.to_thread(self.before_progress_release.wait)
            on_progress(
                DownloadProgress(
                    stage="downloading",
                    percent=10.0,
                    downloaded_bytes=10,
                    total_bytes=100,
                    speed_bps=5.0,
                    eta_seconds=18,
                )
            )
            self.entered.set()
            if self.wait_after_progress or url in self.wait_urls:
                try:
                    await asyncio.to_thread(self.release.wait)
                except asyncio.CancelledError:
                    self.cancelled.set()
                    raise
            error = self.error_by_url.get(url, self.error)
            if error is not None:
                raise error

            content = self.content_by_url.get(url, self.content)
            final = workspace / f"prepared.{plan.container}"
            final.write_bytes(content)
            on_progress(
                DownloadProgress(
                    stage="processing",
                    percent=None,
                    downloaded_bytes=len(content),
                    total_bytes=len(content),
                )
            )
            audio_only = plan.kind == "audio"
            return ExecutedDownload(
                path=final,
                width=None if audio_only else self.width,
                height=None if audio_only else self.height,
                fps=None if audio_only else self.fps,
                video_codec=None if audio_only else self.video_codec,
                audio_codec=self.audio_codec,
                duration_seconds=duration_seconds,
                transcoded=plan.transcoded,
                audio_bitrate_kbps=self.audio_bitrate_kbps,
                channels=self.channels,
                sample_rate_hz=self.sample_rate_hz,
            )
        finally:
            with self._counter_lock:
                self.active -= 1

