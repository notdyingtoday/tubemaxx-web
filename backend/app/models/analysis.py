"""Normalized metadata returned by the analysis endpoint."""

from typing import Literal

from pydantic import BaseModel, Field

# MP3 encoding targets that the backend can produce. These are output
# bitrates, not a promise that the source contains that much detail.
MP3_TARGET_BITRATES = (320, 256, 192, 128)


class FormatInfo(BaseModel):
    """A single downloadable format reported by the media engine."""

    format_id: str
    ext: str | None = None
    vcodec: str | None = None
    acodec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    tbr: float | None = None
    vbr: float | None = None
    abr: float | None = None
    filesize: int | None = None
    filesize_approx: int | None = None
    protocol: str | None = None
    format_note: str | None = None
    audio_channels: int | None = None
    language: str | None = None
    dynamic_range: str | None = None
    has_video: bool
    has_audio: bool


class VideoCapabilities(BaseModel):
    """Video options that the returned formats actually support."""

    containers: list[str]
    resolutions: list[int]
    frame_rates: list[int]
    max_height: int | None = None
    max_fps: int | None = None
    has_hdr: bool = False


class AudioCapabilities(BaseModel):
    """Audio options that the returned formats actually support.

    ``bitrates`` contains source-matched targets for conversion containers
    such as M4A. ``mp3_bitrates`` lists the MP3 encoder targets independently
    of the source bitrate because MP3 conversion is allowed to produce a
    higher output bitrate than the source. It never adds source detail.
    """

    containers: list[str]
    bitrates: list[int]
    source_max_bitrate: int | None = None
    channels: list[int]
    mp3_bitrates: list[int] = Field(default_factory=list)


class Capabilities(BaseModel):
    video: VideoCapabilities
    audio: AudioCapabilities
    ffmpeg_available: bool


class FormatCatalog(BaseModel):
    video: list[FormatInfo]
    audio: list[FormatInfo]
    capabilities: Capabilities


class VideoAnalysis(BaseModel):
    kind: Literal["video"] = "video"
    id: str
    url: str
    title: str
    channel: str | None = None
    channel_id: str | None = None
    duration_seconds: int | None = None
    view_count: int | None = None
    thumbnail: str | None = None
    upload_date: str | None = None
    live_status: str = "not_live"
    is_live: bool = False
    availability: str | None = None
    age_limit: int | None = None
    formats: FormatCatalog


class PlaylistEntry(BaseModel):
    index: int
    id: str
    url: str
    title: str
    channel: str | None = None
    duration_seconds: int | None = None
    thumbnail: str | None = None
    view_count: int | None = None
    live_status: str | None = None


class PlaylistAnalysis(BaseModel):
    kind: Literal["playlist"] = "playlist"
    id: str
    url: str
    title: str
    channel: str | None = None
    thumbnail: str | None = None
    entry_count: int | None = None
    returned_count: int
    skipped_entries: int = 0
    truncated: bool = False
    limit: int
    entries: list[PlaylistEntry]
    formats: FormatCatalog | None = None
    formats_source: Literal["first_entry"] | None = None
    formats_error: str | None = None


AnalyzeResponse = VideoAnalysis | PlaylistAnalysis


class AnalyzeRequest(BaseModel):
    url: str
    mode: Literal["video", "playlist"] = "video"
