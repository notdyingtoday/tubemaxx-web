"""Normalization of yt-dlp output into stable API models."""

import logging
import time
from typing import Any

from app.core.errors import AppError
from app.core.timing import current_analysis_timing_id
from app.models.analysis import (
    MP3_TARGET_BITRATES,
    AudioCapabilities,
    Capabilities,
    FormatCatalog,
    FormatInfo,
    PlaylistAnalysis,
    PlaylistEntry,
    VideoAnalysis,
    VideoCapabilities,
)
from app.services.ytdlp import MediaEngine

logger = logging.getLogger(__name__)

_HDR_LEVELS = frozenset({"hdr", "hdr10", "hdr10+", "hlg", "dolby vision"})
_IGNORED_EXTENSIONS = frozenset({"mhtml"})
_CONVERSION_CONTAINERS = ("mp3", "m4a", "flac")
# Source-matched targets used for containers where encoding above the source
# bitrate is not useful (for example M4A). MP3 has its own fixed target list
# exposed as ``mp3_bitrates`` so clients can choose a standard output bitrate
# even when the source is lower; that does not add source detail.
_AUDIO_TARGET_STEPS = (320, 256, 192, 160, 128, 96, 64, 48)
_MAX_AUDIO_TARGETS = 3
# Very low frame rates are usually low-resolution HLS variants rather than a
# meaningful choice; they are hidden unless the whole video is low frame rate.
_MIN_STANDARD_FPS = 24


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(float(value), 3)


def _as_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _pick_thumbnail(info: dict[str, Any]) -> str | None:
    direct = _as_str(info.get("thumbnail"))
    if direct:
        return direct
    thumbnails = info.get("thumbnails")
    if not isinstance(thumbnails, list):
        return None
    best: str | None = None
    best_area = -1
    for item in thumbnails:
        if not isinstance(item, dict):
            continue
        url = _as_str(item.get("url"))
        if not url:
            continue
        area = (_as_int(item.get("width")) or 0) * (_as_int(item.get("height")) or 0)
        if area >= best_area:
            best_area = area
            best = url
    return best


def _format_upload_date(raw: Any) -> str | None:
    text = _as_str(raw)
    if text is None or len(text) != 8 or not text.isdigit():
        return None
    return f"{text[0:4]}-{text[4:6]}-{text[6:8]}"


def _normalize_format(raw: dict[str, Any]) -> FormatInfo | None:
    ext = _as_str(raw.get("ext"))
    if ext in _IGNORED_EXTENSIONS:
        return None

    vcodec = _as_str(raw.get("vcodec"))
    acodec = _as_str(raw.get("acodec"))
    has_video = vcodec is not None and vcodec != "none"
    has_audio = acodec is not None and acodec != "none"
    if not has_video and not has_audio:
        return None

    format_id = _as_str(raw.get("format_id"))
    if format_id is None:
        return None

    return FormatInfo(
        format_id=format_id,
        ext=ext,
        vcodec=vcodec,
        acodec=acodec,
        width=_as_int(raw.get("width")),
        height=_as_int(raw.get("height")),
        fps=_as_float(raw.get("fps")),
        tbr=_as_float(raw.get("tbr")),
        vbr=_as_float(raw.get("vbr")),
        abr=_as_float(raw.get("abr")),
        filesize=_as_int(raw.get("filesize")),
        filesize_approx=_as_int(raw.get("filesize_approx")),
        protocol=_as_str(raw.get("protocol")),
        format_note=_as_str(raw.get("format_note")),
        audio_channels=_as_int(raw.get("audio_channels")),
        language=_as_str(raw.get("language")),
        dynamic_range=_as_str(raw.get("dynamic_range")),
        has_video=has_video,
        has_audio=has_audio,
    )


def normalize_formats(info: dict[str, Any], *, ffmpeg_available: bool) -> FormatCatalog:
    """Build the catalog of usable formats and the options they support."""
    raw_formats = info.get("formats")
    if not isinstance(raw_formats, list):
        raw_formats = []

    formats: list[FormatInfo] = []
    for raw in raw_formats:
        if not isinstance(raw, dict):
            continue
        normalized = _normalize_format(raw)
        if normalized is not None:
            formats.append(normalized)

    video = sorted(
        (f for f in formats if f.has_video),
        key=lambda f: (-(f.height or 0), -(f.fps or 0), -(f.tbr or 0)),
    )
    audio = [f for f in formats if f.has_audio and not f.has_video]
    if not audio:
        # Some sources only expose progressive streams that carry audio.
        audio = [f for f in formats if f.has_audio]
    audio.sort(key=lambda f: -(f.abr or f.tbr or 0))

    if not video and not audio:
        raise AppError("no_formats", "No downloadable formats were found.", 422)

    video_containers = sorted({f.ext for f in video if f.ext})
    if ffmpeg_available and video:
        # Any stream can be muxed into Matroska with FFmpeg available.
        video_containers = sorted({*video_containers, "mkv"})

    resolutions = sorted({f.height for f in video if f.height}, reverse=True)
    rounded_rates = sorted(
        {round(f.fps) for f in video if f.fps and f.fps >= 1},
        reverse=True,
    )
    frame_rates = [rate for rate in rounded_rates if rate >= _MIN_STANDARD_FPS]
    if not frame_rates:
        frame_rates = rounded_rates

    source_bitrates = sorted(
        {round(f.abr) for f in audio if f.abr and f.abr > 0},
        reverse=True,
    )
    source_max = source_bitrates[0] if source_bitrates else None
    target_bitrates = (
        [step for step in _AUDIO_TARGET_STEPS if step <= source_max][:_MAX_AUDIO_TARGETS]
        if source_max is not None
        else []
    )
    mp3_bitrates = (
        list(MP3_TARGET_BITRATES) if ffmpeg_available and audio else []
    )
    channels = sorted(
        {f.audio_channels for f in audio if f.audio_channels},
        reverse=True,
    )

    capabilities = Capabilities(
        video=VideoCapabilities(
            containers=video_containers,
            resolutions=resolutions,
            frame_rates=frame_rates,
            max_height=max(resolutions) if resolutions else None,
            max_fps=max(frame_rates) if frame_rates else None,
            has_hdr=any(
                (f.dynamic_range or "").lower() in _HDR_LEVELS for f in video
            ),
        ),
        audio=AudioCapabilities(
            containers=list(_CONVERSION_CONTAINERS) if ffmpeg_available else [],
            bitrates=target_bitrates,
            source_max_bitrate=source_max,
            channels=channels,
            mp3_bitrates=mp3_bitrates,
        ),
        ffmpeg_available=ffmpeg_available,
    )

    return FormatCatalog(video=video, audio=audio, capabilities=capabilities)


def normalize_video(info: dict[str, Any], *, ffmpeg_available: bool) -> VideoAnalysis:
    """Build a :class:`VideoAnalysis` from a single-video yt-dlp payload."""
    if info.get("_has_drm"):
        raise AppError(
            "drm_protected",
            "This video is DRM protected and cannot be analyzed.",
            422,
        )

    video_id = _as_str(info.get("id"))
    if video_id is None:
        raise AppError("analysis_failed", "This video could not be analyzed.", 502)

    catalog = normalize_formats(info, ffmpeg_available=ffmpeg_available)

    return VideoAnalysis(
        id=video_id,
        url=_as_str(info.get("webpage_url")) or f"https://www.youtube.com/watch?v={video_id}",
        title=_as_str(info.get("title")) or "Untitled video",
        channel=_as_str(info.get("channel")) or _as_str(info.get("uploader")),
        channel_id=_as_str(info.get("channel_id")),
        duration_seconds=_as_int(info.get("duration")),
        view_count=_as_int(info.get("view_count")),
        thumbnail=_pick_thumbnail(info),
        upload_date=_format_upload_date(info.get("upload_date")),
        live_status=_as_str(info.get("live_status")) or "not_live",
        is_live=bool(info.get("is_live")),
        availability=_as_str(info.get("availability")),
        age_limit=_as_int(info.get("age_limit")),
        formats=catalog,
    )


def _normalize_entry(raw: dict[str, Any], index: int) -> PlaylistEntry | None:
    video_id = _as_str(raw.get("id"))
    if video_id is None:
        return None
    return PlaylistEntry(
        index=index,
        id=video_id,
        url=_as_str(raw.get("url")) or f"https://www.youtube.com/watch?v={video_id}",
        title=_as_str(raw.get("title")) or "Untitled video",
        channel=_as_str(raw.get("channel")) or _as_str(raw.get("uploader")),
        duration_seconds=_as_int(raw.get("duration")),
        thumbnail=_pick_thumbnail(raw),
        view_count=_as_int(raw.get("view_count")),
        live_status=_as_str(raw.get("live_status")),
    )


def build_playlist(
    info: dict[str, Any],
    *,
    limit: int,
    catalog: FormatCatalog | None = None,
    formats_error: str | None = None,
) -> PlaylistAnalysis:
    """Build a :class:`PlaylistAnalysis` from a flat playlist payload."""
    raw_entries = info.get("entries")
    if not isinstance(raw_entries, list):
        raw_entries = []

    entries: list[PlaylistEntry] = []
    skipped_entries = 0
    for raw in raw_entries:
        if not isinstance(raw, dict):
            skipped_entries += 1
            continue
        entry = _normalize_entry(raw, len(entries) + 1)
        if entry is None:
            skipped_entries += 1
            continue
        entries.append(entry)

    if not entries:
        raise AppError("playlist_empty", "That playlist has no items to analyze.", 422)

    total = _as_int(info.get("playlist_count"))
    known_entries = len(entries) + skipped_entries
    truncated = (total is not None and total > known_entries) or (
        total is None and len(raw_entries) >= limit
    )

    playlist_id = _as_str(info.get("id")) or ""

    return PlaylistAnalysis(
        id=playlist_id,
        url=_as_str(info.get("webpage_url"))
        or f"https://www.youtube.com/playlist?list={playlist_id}",
        title=_as_str(info.get("title")) or "Untitled playlist",
        channel=_as_str(info.get("channel")) or _as_str(info.get("uploader")),
        thumbnail=_pick_thumbnail(info),
        entry_count=total,
        returned_count=len(entries),
        skipped_entries=skipped_entries,
        truncated=truncated,
        limit=limit,
        entries=entries,
        formats=catalog,
        formats_source="first_entry" if catalog is not None else None,
        formats_error=formats_error,
    )


async def analyze_video(
    engine: MediaEngine,
    url: str,
    *,
    ffmpeg_available: bool,
) -> VideoAnalysis:
    timing_id = current_analysis_timing_id()
    started = time.perf_counter()

    info = await engine.video_info(url)
    ytdlp_ms = (time.perf_counter() - started) * 1000.0

    normalize_started = time.perf_counter()
    analysis = normalize_video(info, ffmpeg_available=ffmpeg_available)
    normalize_ms = (time.perf_counter() - normalize_started) * 1000.0

    logger.info(
        "analysis.video id=%s ytdlp_ms=%.2f normalize_ms=%.2f total_ms=%.2f "
        "raw_formats=%s video_formats=%s audio_formats=%s",
        timing_id,
        ytdlp_ms,
        normalize_ms,
        (time.perf_counter() - started) * 1000.0,
        len(info.get("formats") or []),
        len(analysis.formats.video),
        len(analysis.formats.audio),
    )
    return analysis


async def analyze_playlist(
    engine: MediaEngine,
    url: str,
    *,
    limit: int,
    ffmpeg_available: bool,
) -> PlaylistAnalysis:
    """Enumerate a playlist and sample the first entry for format options.

    Format options vary per item; the first analyzable entry is used as a
    representative sample and is reported as such. A failure to sample does not
    fail the playlist.
    """
    timing_id = current_analysis_timing_id()
    started = time.perf_counter()

    info = await engine.playlist_info(url, limit=limit)
    enumerate_ms = (time.perf_counter() - started) * 1000.0

    raw_entries = info.get("entries")
    first_id: str | None = None
    if isinstance(raw_entries, list):
        for raw in raw_entries:
            if isinstance(raw, dict) and _as_str(raw.get("id")):
                first_id = _as_str(raw.get("id"))
                break

    catalog: FormatCatalog | None = None
    formats_error: str | None = None
    sample_ms = 0.0
    if first_id is not None:
        sample_started = time.perf_counter()
        try:
            sample = await engine.video_info(f"https://www.youtube.com/watch?v={first_id}")
            catalog = normalize_formats(sample, ffmpeg_available=ffmpeg_available)
        except AppError as exc:
            formats_error = exc.code
        except Exception:  # noqa: BLE001 - a sample failure must not fail the playlist
            formats_error = "analysis_failed"
        sample_ms = (time.perf_counter() - sample_started) * 1000.0

    build_started = time.perf_counter()
    analysis = build_playlist(
        info,
        limit=limit,
        catalog=catalog,
        formats_error=formats_error,
    )
    build_ms = (time.perf_counter() - build_started) * 1000.0

    logger.info(
        "analysis.playlist id=%s enumerate_ms=%.2f sample_ms=%.2f "
        "build_ms=%.2f total_ms=%.2f entries=%s formats_error=%s",
        timing_id,
        enumerate_ms,
        sample_ms,
        build_ms,
        (time.perf_counter() - started) * 1000.0,
        len(analysis.entries),
        formats_error or "-",
    )
    return analysis


async def enumerate_playlist_for_download(
    engine: MediaEngine,
    url: str,
    *,
    limit: int,
) -> PlaylistAnalysis:
    """Enumerate a download playlist without downloading any media.

    One extra entry is requested so an exactly-full playlist can be told apart
    from an oversized one. Playlists above the policy limit are rejected rather
    than silently downloading only a prefix.
    """
    info = await engine.playlist_info(url, limit=limit + 1)
    raw_entries = info.get("entries")
    if not isinstance(raw_entries, list):
        raw_entries = []

    total = _as_int(info.get("playlist_count"))
    if len(raw_entries) > limit or (total is not None and total > limit):
        reported = str(total) if total is not None else f"more than {limit}"
        raise AppError(
            "playlist_too_large",
            f"This playlist has {reported} items; downloads are limited to {limit}.",
            422,
        )

    analysis = build_playlist(info, limit=limit)
    # The extra-entry probe proved that no entries were omitted. A reported
    # total larger than the usable entries means unavailable entries, not a
    # truncated enumeration; the job reports those in its skipped count.
    return analysis.model_copy(update={"truncated": False})
