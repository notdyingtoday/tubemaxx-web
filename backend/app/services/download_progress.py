"""Parsing of real yt-dlp download progress.

Two input shapes are understood:

* the machine-readable template passed by the downloader, and
* yt-dlp's ordinary ``[download] 12.3% of ...`` lines as a fallback.

The parser never fabricates progress. Fields that yt-dlp does not report stay
``None`` so the API can omit them or display an honest indeterminate state.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.models.download import DownloadProgress, ProgressStage

PROGRESS_MARKER = "__TUBEMAX_PROGRESS__"

_UNIT_BYTES = {
    "b": 1,
    "kb": 1000,
    "kib": 1024,
    "mb": 1000**2,
    "mib": 1024**2,
    "gb": 1000**3,
    "gib": 1024**3,
    "tb": 1000**4,
    "tib": 1024**4,
}

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_DOWNLOAD_LINE = re.compile(
    r"\[download\]\s+"
    r"(?P<percent>\d{1,3}(?:\.\d+)?)%"
    r"(?:\s+of\s+~?\s*(?P<size>\d+(?:\.\d+)?)\s*(?P<size_unit>[KMGT]?i?B))?"
    r"(?:\s+at\s+(?P<speed>\d+(?:\.\d+)?)\s*(?P<speed_unit>[KMGT]?i?B)/s)?"
    r"(?:\s+ETA\s+(?P<eta>\d+(?::\d{1,2}){0,2}))?",
    re.IGNORECASE,
)
_NUMERIC = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


@dataclass(frozen=True)
class ParsedProgress:
    """A single parsed progress line before it is aggregated across streams."""

    status: str | None = None
    percent: float | None = None
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    speed_bps: float | None = None
    eta_seconds: int | None = None


def _number(value: str | None) -> float | None:
    text = (value or "").strip()
    if not text or text.lower() in {"na", "n/a", "none", "null"}:
        return None
    if not _NUMERIC.match(text):
        return None
    number = float(text)
    return number if math.isfinite(number) and number >= 0 else None


def _bytes(value: str | None, unit: str | None) -> int | None:
    number = _number(value)
    if number is None:
        return None
    multiplier = _UNIT_BYTES.get((unit or "b").lower())
    if multiplier is None:
        return None
    return int(round(number * multiplier))


def _eta(value: str | None) -> int | None:
    text = (value or "").strip()
    if not text:
        return None
    if ":" not in text:
        number = _number(text)
        return int(number) if number is not None else None

    parts = text.split(":")
    if not all(part.isdigit() for part in parts):
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds


def _clamp_percent(value: float | None) -> float | None:
    if value is None:
        return None
    return round(min(max(value, 0.0), 100.0), 2)


def parse_progress_line(line: str) -> ParsedProgress | None:
    """Parse one yt-dlp progress line, returning ``None`` for other output."""
    text = _ANSI.sub("", (line or "")).strip()
    if not text:
        return None

    if PROGRESS_MARKER in text:
        payload = text.split(PROGRESS_MARKER, 1)[1]
        if payload.startswith("|"):
            payload = payload[1:]
        fields = payload.split("|")
        while len(fields) < 6:
            fields.append("")
        status = fields[0].strip().lower() or None
        downloaded = _number(fields[1])
        total = _number(fields[2])
        estimate = _number(fields[3])
        speed = _number(fields[4])
        eta = _number(fields[5])

        reported_total = total if total and total > 0 else estimate
        percent = None
        if downloaded is not None and reported_total:
            percent = downloaded / reported_total * 100
        if status == "finished":
            percent = 100.0

        return ParsedProgress(
            status=status,
            percent=_clamp_percent(percent),
            downloaded_bytes=int(downloaded) if downloaded is not None else None,
            total_bytes=int(reported_total) if reported_total else None,
            speed_bps=speed,
            eta_seconds=int(eta) if eta is not None else None,
        )

    match = _DOWNLOAD_LINE.search(text)
    if match is None:
        return None

    percent = _number(match.group("percent"))
    total = _bytes(match.group("size"), match.group("size_unit"))
    speed = _bytes(match.group("speed"), match.group("speed_unit"))
    downloaded = int(round(total * percent / 100)) if total is not None and percent else None

    return ParsedProgress(
        status="finished" if percent is not None and percent >= 100 else "downloading",
        percent=_clamp_percent(percent),
        downloaded_bytes=downloaded,
        total_bytes=total,
        speed_bps=float(speed) if speed is not None else None,
        eta_seconds=_eta(match.group("eta")),
    )


class ProgressTracker:
    """Aggregate progress for one or more sequential yt-dlp downloads."""

    def __init__(self, expected_sizes: Sequence[int | None]) -> None:
        self._expected = [size if size and size > 0 else None for size in expected_sizes]
        self._downloaded = [0 for _ in expected_sizes]
        self._totals: list[int | None] = list(self._expected)
        self._finished = [False for _ in expected_sizes]
        self._speed: float | None = None
        self._eta: int | None = None

    @property
    def stream_count(self) -> int:
        return len(self._downloaded)

    def _aggregate(self, stage: str, *, current_percent: float | None = None) -> DownloadProgress:
        downloaded = sum(self._downloaded)
        totals_known = all(total is not None for total in self._totals)
        total = sum(total for total in self._totals if total is not None) if totals_known else None

        percent: float | None = None
        if total is not None and total > 0:
            percent = downloaded / total * 100
        elif current_percent is not None:
            # A single stream can still report a trustworthy percentage when the
            # overall size is unknown. With multiple streams this would be
            # misleading, so it is only used for one stream.
            percent = current_percent if self.stream_count == 1 else None

        eta = self._eta
        if total is not None and self._speed and self._speed > 0:
            eta = max(0, int(round((total - downloaded) / self._speed)))
        if stage == "completed":
            percent = 100.0
            eta = 0
        elif stage == "processing":
            percent = None
            eta = None

        return DownloadProgress(
            stage=stage,
            percent=_clamp_percent(percent),
            downloaded_bytes=downloaded,
            total_bytes=total,
            speed_bps=self._speed if stage == "downloading" else None,
            eta_seconds=eta,
        )

    def update(self, stream_index: int, parsed: ParsedProgress) -> DownloadProgress:
        """Apply one parsed line and return aggregate progress."""
        if not 0 <= stream_index < self.stream_count:
            raise IndexError("stream index out of range")

        self._speed = parsed.speed_bps
        self._eta = parsed.eta_seconds
        if parsed.downloaded_bytes is not None:
            self._downloaded[stream_index] = parsed.downloaded_bytes
        if parsed.total_bytes is not None and parsed.total_bytes > 0:
            self._totals[stream_index] = parsed.total_bytes
        if parsed.status == "finished":
            self.finish_stream(stream_index, self._totals[stream_index])
        return self._aggregate("downloading", current_percent=parsed.percent)

    def finish_stream(self, stream_index: int, size: int | None) -> DownloadProgress:
        """Mark a stream complete using its final on-disk size when known."""
        if not 0 <= stream_index < self.stream_count:
            raise IndexError("stream index out of range")
        self._finished[stream_index] = True
        if size is not None:
            self._downloaded[stream_index] = size
            self._totals[stream_index] = size
        return self._aggregate("downloading")

    def _non_transfer_progress(self, stage: ProgressStage) -> DownloadProgress:
        """Return an honest state for a phase that is not transferring bytes.

        Internal byte counters are retained so a later stream still aggregates
        against everything already downloaded, but no stale percentage, speed,
        ETA, or downloaded-byte count is exposed.
        """
        self._speed = None
        self._eta = None
        return DownloadProgress(stage=stage)

    def preparing_progress(self) -> DownloadProgress:
        """Progress while yt-dlp resolves a stream and before bytes move."""
        return self._non_transfer_progress("preparing")

    def processing_progress(self) -> DownloadProgress:
        """Progress while FFmpeg merges or converts; percentage is withheld."""
        return self._non_transfer_progress("processing")

    def finalizing_progress(self) -> DownloadProgress:
        """Progress while the produced file is verified and recorded."""
        return self._non_transfer_progress("finalizing")
