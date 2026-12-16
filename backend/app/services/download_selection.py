"""Choose real media formats for a requested video download.

yt-dlp always receives a concrete format id selected from the analysis
response; it never receives a client-supplied format expression. Streams are
preferred that already fit the requested container, but quality is the primary
criterion. FFmpeg is used to merge streams and to convert codecs only when the
target container requires it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.core.errors import AppError
from app.models.analysis import MP3_TARGET_BITRATES, FormatInfo, VideoAnalysis
from app.models.download import AudioContainer, DownloadContainer

StreamAction = Literal["copy", "encode"]

_AUDIO_TARGET_STEPS = (320, 256, 192, 160, 128, 96, 64, 48)
_AUDIO_COPY_CODECS = {
    "mp3": frozenset({"mp3"}),
    "m4a": frozenset({"mp4a", "aac"}),
    "flac": frozenset({"flac"}),
}

# Codecs that can be copied into each container. MP4 deliberately favors the
# broadly compatible H.264/AAC path; VP9/Opus are converted rather than copied
# into MP4 so the "most compatible" label stays honest.
_VIDEO_CODECS = {
    "mp4": frozenset({"avc1", "avc3", "h264", "hev1", "hvc1", "hevc", "h265", "av01", "av1"}),
    "webm": frozenset({"vp8", "vp9", "vp09", "av01", "av1"}),
    "mkv": None,
}
_AUDIO_CODECS = {
    "mp4": frozenset({"mp4a", "aac", "mp3"}),
    "webm": frozenset({"opus", "vorbis"}),
    "mkv": None,
}


def _codec_family(codec: str | None) -> str:
    return (codec or "").split(".", 1)[0].strip().lower().replace("-", "")


def _video_can_copy(codec: str | None, container: str) -> bool:
    allowed = _VIDEO_CODECS[container]
    return allowed is None or _codec_family(codec) in allowed


def _audio_can_copy(codec: str | None, container: str) -> bool:
    allowed = _AUDIO_CODECS[container]
    return allowed is None or _codec_family(codec) in allowed


def _size(format_info: FormatInfo) -> int | None:
    return format_info.filesize or format_info.filesize_approx


@dataclass(frozen=True)
class StreamPlan:
    """One concrete source stream."""

    format_id: str
    ext: str
    vcodec: str | None
    acodec: str | None
    width: int | None
    height: int | None
    fps: float | None
    expected_bytes: int | None
    has_audio: bool
    abr_kbps: int | None = None


@dataclass(frozen=True)
class VideoDownloadPlan:
    """Everything the executor needs to produce the final file."""

    container: DownloadContainer
    video: StreamPlan
    audio: StreamPlan | None
    video_action: StreamAction
    audio_action: StreamAction
    expected_bytes: int | None
    transcoded: bool
    requires_ffmpeg: bool
    kind: Literal["video"] = "video"


@dataclass(frozen=True)
class AudioDownloadPlan:
    """Everything the executor needs to produce an audio-only file."""

    container: AudioContainer
    source: StreamPlan
    action: StreamAction
    bitrate_kbps: int | None
    expected_bytes: int | None
    transcoded: bool
    requires_ffmpeg: bool
    kind: Literal["audio"] = "audio"


DownloadPlan = VideoDownloadPlan | AudioDownloadPlan


def _to_stream(format_info: FormatInfo) -> StreamPlan:
    return StreamPlan(
        format_id=format_info.format_id,
        ext=(format_info.ext or "bin").lower(),
        vcodec=format_info.vcodec,
        acodec=format_info.acodec,
        width=format_info.width,
        height=format_info.height,
        fps=format_info.fps,
        expected_bytes=_size(format_info),
        has_audio=format_info.has_audio,
        abr_kbps=round(format_info.abr) if format_info.abr else None,
    )


def _quality_key(format_info: FormatInfo, *, container: str, compatible: bool) -> tuple:
    """Higher is better. Container compatibility only breaks quality ties."""
    return (
        format_info.height or 0,
        format_info.fps or 0,
        int(compatible),
        format_info.tbr or format_info.vbr or format_info.abr or 0,
        _size(format_info) or 0,
        int((format_info.ext or "").lower() == container),
    )


def _select_video(
    analysis: VideoAnalysis,
    *,
    container: str,
    max_height: int | None,
    max_fps: int | None,
) -> FormatInfo:
    video_formats = [f for f in analysis.formats.video if f.has_video]
    if not video_formats:
        raise AppError(
            "no_video_format",
            "This item does not have a downloadable video stream.",
            422,
        )

    candidates = video_formats
    if max_height is not None:
        candidates = [
            f for f in candidates if f.height is not None and f.height <= max_height
        ]
        if not candidates:
            raise AppError(
                "resolution_unavailable",
                "The requested resolution is not available for this video.",
                422,
            )

    if max_fps is not None:
        candidates = [f for f in candidates if f.fps is not None and f.fps <= max_fps]
        if not candidates:
            raise AppError(
                "frame_rate_unavailable",
                "The requested frame rate is not available for this video.",
                422,
            )

    return max(
        candidates,
        key=lambda f: _quality_key(
            f,
            container=container,
            compatible=_video_can_copy(f.vcodec, container),
        ),
    )


def _select_audio(analysis: VideoAnalysis, *, container: str) -> FormatInfo | None:
    audio_formats = [f for f in analysis.formats.audio if f.has_audio and not f.has_video]
    if not audio_formats:
        return None
    return max(
        audio_formats,
        key=lambda f: (
            int(_audio_can_copy(f.acodec, container)),
            f.abr or f.tbr or 0,
            _size(f) or 0,
            int((f.ext or "").lower() == container),
        ),
    )


def _audio_only_formats(analysis: VideoAnalysis) -> list[FormatInfo]:
    return [f for f in analysis.formats.audio if f.has_audio and not f.has_video]


def _audio_can_copy_source(format_info: FormatInfo, container: AudioContainer) -> bool:
    return _codec_family(format_info.acodec) in _AUDIO_COPY_CODECS[container]


def _default_audio_bitrate(source_max: int | None) -> int:
    if source_max is not None:
        for step in _AUDIO_TARGET_STEPS:
            if step <= source_max:
                return step
        return max(32, min(48, source_max))
    return 192


def _default_mp3_bitrate(source_max: int | None) -> int:
    """Return the highest MP3 target that does not exceed the source.

    When the source is below every supported target, use the lowest supported
    MP3 target. The UI labels targets above the source as output-only choices.
    """
    if source_max is not None:
        for step in MP3_TARGET_BITRATES:
            if step <= source_max:
                return step
    return MP3_TARGET_BITRATES[-1]


def select_audio_plan(
    analysis: VideoAnalysis,
    *,
    container: AudioContainer,
    bitrate_kbps: int | None,
    convert: bool,
    ffmpeg_available: bool,
) -> AudioDownloadPlan:
    """Select one real audio-only source stream and the processing it needs.

    Conversion requests transcode to the requested container/bitrate through
    yt-dlp's FFmpeg post-processor. MP3 accepts the standard encoder targets
    even when the source is lower; M4A stays source-matched. Without conversion
    only a source codec that is already compatible with the requested container
    is accepted, so the output is copied rather than silently re-encoded.
    """
    sources = _audio_only_formats(analysis)
    if not sources:
        raise AppError(
            "audio_unavailable",
            "This item does not have a downloadable audio-only stream.",
            422,
        )

    capabilities = analysis.formats.capabilities.audio
    source_max = capabilities.source_max_bitrate

    if not convert and bitrate_kbps is not None:
        raise AppError(
            "bitrate_not_applicable",
            "A bitrate cannot be applied when conversion is disabled.",
            422,
        )
    if convert and container == "flac" and bitrate_kbps is not None:
        raise AppError(
            "bitrate_not_applicable",
            "FLAC is lossless and does not use a target bitrate.",
            422,
        )

    if convert:
        if not ffmpeg_available:
            raise AppError(
                "ffmpeg_unavailable",
                "FFmpeg is required for audio conversion but is not available.",
                503,
            )
        if container not in capabilities.containers:
            raise AppError(
                "container_unavailable",
                "The requested audio format is not available for this video.",
                422,
            )
        source = max(
            sources,
            key=lambda f: (
                f.abr or f.tbr or 0,
                _size(f) or 0,
            ),
        )
        target_bitrate: int | None = None
        if container == "mp3":
            # MP3 targets are output bitrates, so they are not capped by the
            # source. A higher target does not add detail to the source.
            allowed_mp3 = tuple(capabilities.mp3_bitrates) or MP3_TARGET_BITRATES
            if bitrate_kbps is not None and bitrate_kbps not in allowed_mp3:
                raise AppError(
                    "bitrate_unavailable",
                    "The requested MP3 bitrate is not supported.",
                    422,
                )
            target_bitrate = (
                bitrate_kbps
                if bitrate_kbps is not None
                else _default_mp3_bitrate(source_max)
            )
        elif container == "m4a":
            # M4A targets remain source-matched. Encoding AAC above the source
            # bitrate cannot add detail, so only the reported targets are valid.
            allowed_m4a = tuple(capabilities.bitrates)
            if bitrate_kbps is not None and bitrate_kbps not in allowed_m4a:
                raise AppError(
                    "bitrate_unavailable",
                    "The requested M4A bitrate is not available for this source.",
                    422,
                )
            target_bitrate = (
                bitrate_kbps
                if bitrate_kbps is not None
                else _default_audio_bitrate(source_max)
            )
        return AudioDownloadPlan(
            container=container,
            source=_to_stream(source),
            action="encode",
            bitrate_kbps=target_bitrate,
            expected_bytes=_size(source),
            transcoded=True,
            requires_ffmpeg=True,
        )

    compatible = [
        f for f in sources if _audio_can_copy_source(f, container)
    ]
    if not compatible:
        raise AppError(
            "conversion_required",
            "This source audio cannot be saved in that format without conversion. "
            "Enable conversion or choose a compatible format.",
            422,
        )
    source = max(compatible, key=lambda f: (f.abr or f.tbr or 0, _size(f) or 0))
    stream = _to_stream(source)
    requires_ffmpeg = stream.ext != container
    if requires_ffmpeg and not ffmpeg_available:
        raise AppError(
            "ffmpeg_unavailable",
            "FFmpeg is required to remux this audio but is not available.",
            503,
        )
    return AudioDownloadPlan(
        container=container,
        source=stream,
        action="copy",
        bitrate_kbps=None,
        expected_bytes=_size(source),
        transcoded=False,
        requires_ffmpeg=requires_ffmpeg,
    )


def select_video_plan(
    analysis: VideoAnalysis,
    *,
    container: DownloadContainer,
    max_height: int | None,
    max_fps: int | None,
    ffmpeg_available: bool,
) -> VideoDownloadPlan:
    """Select source streams and the minimum processing required."""
    if not any(f.has_video for f in analysis.formats.video):
        raise AppError(
            "no_video_format",
            "This item does not have a downloadable video stream.",
            422,
        )
    if container not in analysis.formats.capabilities.video.containers:
        raise AppError(
            "container_unavailable",
            "The requested container is not available for this video.",
            422,
        )

    selected_video = _select_video(
        analysis,
        container=container,
        max_height=max_height,
        max_fps=max_fps,
    )

    selected_audio: FormatInfo | None = None
    if not selected_video.has_audio:
        selected_audio = _select_audio(analysis, container=container)
        if selected_audio is None:
            raise AppError(
                "audio_unavailable",
                "This video does not have a downloadable audio stream.",
                422,
            )

    video_action: StreamAction = (
        "copy" if _video_can_copy(selected_video.vcodec, container) else "encode"
    )
    audio_codec = selected_audio.acodec if selected_audio is not None else selected_video.acodec
    audio_action: StreamAction = "copy" if _audio_can_copy(audio_codec, container) else "encode"

    sizes = [_size(selected_video)]
    if selected_audio is not None:
        sizes.append(_size(selected_audio))
    expected_bytes = sum(size for size in sizes if size is not None) if all(
        size is not None for size in sizes
    ) else None

    requires_ffmpeg = (
        selected_audio is not None
        or video_action != "copy"
        or audio_action != "copy"
        or selected_video.ext != container
    )
    if requires_ffmpeg and not ffmpeg_available:
        raise AppError(
            "ffmpeg_unavailable",
            "FFmpeg is required to produce this format but is not available.",
            503,
        )

    video = _to_stream(selected_video)
    audio = _to_stream(selected_audio) if selected_audio is not None else None

    return VideoDownloadPlan(
        container=container,
        video=video,
        audio=audio,
        video_action=video_action,
        audio_action=audio_action,
        expected_bytes=expected_bytes,
        transcoded=video_action == "encode" or audio_action == "encode",
        requires_ffmpeg=requires_ffmpeg,
    )
