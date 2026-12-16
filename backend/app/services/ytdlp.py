"""yt-dlp process wrapper.

The engine is intentionally subprocess-based: it is easy to cancel in later
stages, it isolates crashes, and it does not depend on the yt-dlp Python API.
Only validated URLs are passed in by the caller.
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import subprocess
import time
from typing import Any, Protocol

from app.core.errors import AppError
from app.core.timing import current_analysis_timing_id
from app.services.tools import resolve_tool_executable

logger = logging.getLogger(__name__)

_PEM_BLOCK = re.compile(
    r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", re.DOTALL
)


def ensure_system_ca_trusted() -> None:
    """Make yt-dlp trust the system CA bundle named by ``SSL_CERT_FILE``.

    yt-dlp verifies TLS against certifi's bundled roots whenever certifi is
    installed, ignoring ``SSL_CERT_FILE``. Behind a TLS-intercepting egress
    proxy (whose CA lives only in the system bundle) every extraction then
    fails with CERTIFICATE_VERIFY_FAILED. Append any system-bundle certs
    missing from certifi's bundle so both trust stores agree. Idempotent and
    self-healing across proxy CA rotation; a no-op when ``SSL_CERT_FILE``
    is unset or certifi is absent (yt-dlp then uses the system store).
    """
    ca_file = os.environ.get("SSL_CERT_FILE")
    if not ca_file or not os.path.isfile(ca_file):
        return
    try:
        import certifi
    except ImportError:
        return
    try:
        with open(ca_file, encoding="utf-8", errors="replace") as handle:
            system_certs = _PEM_BLOCK.findall(handle.read())
        bundle_path = certifi.where()
        with open(bundle_path, encoding="utf-8", errors="replace") as handle:
            bundle = handle.read()
        missing = [cert for cert in system_certs if cert not in bundle]
        if not missing:
            return
        with open(bundle_path, "a", encoding="utf-8") as handle:
            handle.write("\n" + "\n".join(missing) + "\n")
        logger.info(
            "Added %d system CA cert(s) from %s to certifi bundle %s",
            len(missing),
            ca_file,
            bundle_path,
        )
    except OSError as exc:
        logger.warning("Could not sync system CA bundle into certifi: %s", exc)

# Staging candidate: let yt-dlp use its default cookie-less client set with
# its normal per-client fallback, while explicitly excluding the embedded
# client. Staging comparisons showed the default set provides more usable
# formats and avoids a single-client failure surface. The previous
# "web_embedded" configuration remains the rollback option. The same arguments
# must be used for downloads so the selected format ids remain resolvable.
YOUTUBE_EXTRACTOR_ARGS = (
    "--remote-components",
    "ejs:github",
    "--extractor-args",
    "youtube:player_client=default,-web_embedded",
)

_BASE_ARGS = (
    "--ignore-config",
    "--no-warnings",
    "--no-progress",
    "--dump-single-json",
    "--skip-download",
    "--socket-timeout",
    "15",
    *YOUTUBE_EXTRACTOR_ARGS,
)

# Ordered: the first matching pattern wins. Patterns are matched against
# lower-cased stderr.
_ERROR_PATTERNS: tuple[tuple[str, str, str, int], ...] = (
    ("private video", "private_video", "This video is private.", 403),
    ("sign in to confirm your age", "age_restricted", "This video is age-restricted.", 403),
    ("age-restricted", "age_restricted", "This video is age-restricted.", 403),
    ("members-only", "members_only", "This video is available to channel members only.", 403),
    ("channel's members", "members_only", "This video is available to channel members only.", 403),
    ("join this channel", "members_only", "This video is available to channel members only.", 403),
    (
        "requires payment",
        "premium_only",
        "This video requires a purchase or rental.",
        403,
    ),
    (
        "not available in your country",
        "region_restricted",
        "This video is not available in the server's region.",
        403,
    ),
    (
        "sign in to confirm you're not a bot",
        "bot_check",
        "YouTube asked for verification. Please try again later.",
        503,
    ),
    ("http error 429", "rate_limited", "YouTube is rate-limiting requests. Try again later.", 429),
    ("too many requests", "rate_limited", "YouTube is rate-limiting requests. Try again later.", 429),
    ("playlist does not exist", "playlist_not_found", "That playlist does not exist.", 404),
    ("this live event will begin", "live_upcoming", "This live stream has not started yet.", 409),
    ("premieres in", "live_upcoming", "This video has not premiered yet.", 409),
    ("this video is unavailable", "video_unavailable", "This video is unavailable.", 404),
    ("video unavailable", "video_unavailable", "This video is unavailable.", 404),
    ("this video is not available", "video_unavailable", "This video is unavailable.", 404),
    ("has been removed", "video_removed", "This video has been removed.", 404),
    ("no video formats found", "no_formats", "No downloadable formats were found.", 422),
    ("drm protected", "drm_protected", "This video is DRM protected and cannot be analyzed.", 422),
    ("drm-protected", "drm_protected", "This video is DRM protected and cannot be analyzed.", 422),
    ("unsupported url", "unsupported_url", "That YouTube link is not supported.", 400),
    ("unable to download webpage", "network_error", "Could not reach YouTube. Try again.", 502),
    ("failed to resolve", "network_error", "Could not reach YouTube. Try again.", 502),
    ("getaddrinfo", "network_error", "Could not reach YouTube. Try again.", 502),
    ("temporary failure in name resolution", "network_error", "Could not reach YouTube. Try again.", 502),
    ("connection refused", "network_error", "Could not reach YouTube. Try again.", 502),
    ("timed out", "network_error", "YouTube did not respond in time. Try again.", 502),
    ("http error 5", "upstream_error", "YouTube returned a server error. Try again.", 502),
)

_DEFAULT_ERROR = AppError(
    "analysis_failed",
    "This video could not be analyzed.",
    502,
)


def classify_ytdlp_error(
    stderr: str,
    *,
    default_code: str | None = None,
    default_message: str | None = None,
    default_status: int = 502,
) -> AppError:
    """Translate yt-dlp stderr into a safe, machine-readable error.

    The same YouTube-specific messages are useful for analysis and download,
    but a download fallback must not claim that analysis failed. Callers can
    override the fallback while keeping the shared classification table.
    """
    # yt-dlp emits typographic apostrophes in some messages (for example
    # "you’re not a bot"), so normalise them before substring matching.
    text = (stderr or "").lower().translate(
        str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})
    )
    for needle, code, message, status in _ERROR_PATTERNS:
        if needle in text:
            if code == "analysis_failed" and default_code is not None:
                return AppError(
                    default_code,
                    default_message or message,
                    default_status,
                )
            return AppError(code, message, status)
    return AppError(
        default_code or _DEFAULT_ERROR.code,
        default_message or _DEFAULT_ERROR.message,
        default_status if default_code else _DEFAULT_ERROR.status_code,
    )


class MediaEngine(Protocol):
    """Interface used by the analysis service; faked in tests."""

    async def video_info(self, url: str) -> dict[str, Any]: ...

    async def playlist_info(self, url: str, *, limit: int) -> dict[str, Any]: ...


class YtDlpEngine:
    """Runs yt-dlp and returns its parsed JSON."""

    def __init__(
        self,
        executable: str,
        *,
        timeout: float,
        playlist_timeout: float | None = None,
    ) -> None:
        self._executable = executable
        self._timeout = timeout
        self._playlist_timeout = playlist_timeout or timeout

    async def video_info(self, url: str) -> dict[str, Any]:
        args = [*_BASE_ARGS, "--no-playlist", url]
        return await self._run_json(args, self._timeout, kind="video")

    async def playlist_info(self, url: str, *, limit: int) -> dict[str, Any]:
        args = [
            *_BASE_ARGS,
            "--flat-playlist",
            "--yes-playlist",
            "--playlist-end",
            str(limit),
            url,
        ]
        return await self._run_json(args, self._playlist_timeout, kind="playlist")

    async def _run_json(
        self, args: list[str], timeout: float, *, kind: str
    ) -> dict[str, Any]:
        timing_id = current_analysis_timing_id()
        started = time.perf_counter()

        executable = resolve_tool_executable(self._executable)
        resolve_ms = (time.perf_counter() - started) * 1000.0
        if executable is None:
            raise AppError(
                "media_engine_unavailable",
                "The media engine is not available on the server.",
                503,
            )

        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        kwargs: dict[str, object] = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        spawn_started = time.perf_counter()
        try:
            process = await asyncio.create_subprocess_exec(
                executable,
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                **kwargs,
            )
        except OSError as exc:
            logger.info(
                "analysis.ytdlp id=%s kind=%s outcome=spawn_failed "
                "resolve_ms=%.2f spawn_ms=%.2f",
                timing_id,
                kind,
                resolve_ms,
                (time.perf_counter() - spawn_started) * 1000.0,
            )
            raise AppError(
                "media_engine_unavailable",
                "The media engine could not be started.",
                503,
            ) from exc
        spawn_ms = (time.perf_counter() - spawn_started) * 1000.0

        extract_started = time.perf_counter()
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            await self._terminate(process)
            logger.info(
                "analysis.ytdlp id=%s kind=%s outcome=timeout resolve_ms=%.2f "
                "spawn_ms=%.2f extract_ms=%.2f timeout_s=%.1f",
                timing_id,
                kind,
                resolve_ms,
                spawn_ms,
                (time.perf_counter() - extract_started) * 1000.0,
                timeout,
            )
            raise AppError(
                "analysis_timeout",
                "Analysis took too long. Please try again.",
                504,
            ) from exc
        except asyncio.CancelledError:
            await self._terminate(process)
            raise
        extract_ms = (time.perf_counter() - extract_started) * 1000.0

        if process.returncode != 0:
            logger.info(
                "analysis.ytdlp id=%s kind=%s outcome=error resolve_ms=%.2f "
                "spawn_ms=%.2f extract_ms=%.2f rc=%s stdout_bytes=%s "
                "stderr_bytes=%s",
                timing_id,
                kind,
                resolve_ms,
                spawn_ms,
                extract_ms,
                process.returncode,
                len(stdout),
                len(stderr),
            )
            raise classify_ytdlp_error(stderr.decode("utf-8", errors="replace"))

        parse_started = time.perf_counter()
        try:
            data = json.loads(stdout.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            logger.info(
                "analysis.ytdlp id=%s kind=%s outcome=bad_json resolve_ms=%.2f "
                "spawn_ms=%.2f extract_ms=%.2f parse_ms=%.2f stdout_bytes=%s",
                timing_id,
                kind,
                resolve_ms,
                spawn_ms,
                extract_ms,
                (time.perf_counter() - parse_started) * 1000.0,
                len(stdout),
            )
            raise AppError(
                "analysis_failed",
                "The media engine returned an unexpected response.",
                502,
            ) from exc
        parse_ms = (time.perf_counter() - parse_started) * 1000.0

        if not isinstance(data, dict):
            raise AppError(
                "analysis_failed",
                "The media engine returned an unexpected response.",
                502,
            )
        logger.info(
            "analysis.ytdlp id=%s kind=%s outcome=ok resolve_ms=%.2f "
            "spawn_ms=%.2f extract_ms=%.2f parse_ms=%.2f total_ms=%.2f "
            "stdout_bytes=%s stderr_bytes=%s",
            timing_id,
            kind,
            resolve_ms,
            spawn_ms,
            extract_ms,
            parse_ms,
            (time.perf_counter() - started) * 1000.0,
            len(stdout),
            len(stderr),
        )
        return data

    @staticmethod
    async def _terminate(process: asyncio.subprocess.Process) -> None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        with contextlib.suppress(Exception):
            await process.wait()
