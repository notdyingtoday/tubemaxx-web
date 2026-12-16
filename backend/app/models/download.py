"""API models for video, audio, and playlist download jobs.

Snapshots are the single source of truth. The REST endpoints and WebSocket
events both return the same snapshot shape so a client can reconnect without
having to replay events.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

VideoContainer = Literal["mp4", "webm", "mkv"]
AudioContainer = Literal["mp3", "m4a", "flac"]
DownloadContainer = Literal["mp4", "webm", "mkv", "mp3", "m4a", "flac"]
DownloadKind = Literal["video", "audio"]
DownloadMode = Literal["video", "playlist"]
VIDEO_CONTAINERS = frozenset({"mp4", "webm", "mkv"})
AUDIO_CONTAINERS = frozenset({"mp3", "m4a", "flac"})
DownloadStatus = Literal[
    "queued",
    "analyzing",
    "preparing",
    "downloading",
    "processing",
    "finalizing",
    "cancelling",
    "completed",
    "failed",
    "cancelled",
]
PlaylistItemStatus = Literal[
    "pending",
    "analyzing",
    "downloading",
    "processing",
    "completed",
    "failed",
    "skipped",
    "cancelled",
]
ACTIVE_ITEM_STATUSES = frozenset({"analyzing", "downloading", "processing"})
ProgressStage = Literal[
    "preparing",
    "downloading",
    "processing",
    "finalizing",
    "completed",
]


class DownloadRequest(BaseModel):
    """What the client asks to download.

    Only the media URL, output kind/container, and upper bounds are accepted.
    The server chooses the actual source formats from a fresh analysis so a
    client cannot ask yt-dlp to download an arbitrary format string.

    ``kind`` selects the media type. ``mode`` selects a single video or every
    eligible entry in a playlist. Audio requests use one of ``mp3``, ``m4a``, or
    ``flac``. When ``convert`` is false the source audio is copied without
    re-encoding and the request is rejected if the selected container cannot
    hold the source codec.
    """

    url: str
    mode: DownloadMode = "video"
    kind: DownloadKind = "video"
    container: DownloadContainer = "mp4"
    max_height: int | None = Field(default=None, ge=144, le=4320)
    max_fps: int | None = Field(default=None, ge=1, le=120)
    audio_bitrate: int | None = Field(default=None, ge=32, le=320)
    convert: bool = True

    @model_validator(mode="after")
    def _default_audio_container(self) -> "DownloadRequest":
        if self.kind == "audio" and "container" not in self.model_fields_set:
            self.container = "mp3"
        return self


class DownloadOptions(BaseModel):
    """The validated, client-facing portion of a download request."""

    mode: DownloadMode = "video"
    kind: DownloadKind = "video"
    container: DownloadContainer
    max_height: int | None = None
    max_fps: int | None = None
    audio_bitrate: int | None = None
    convert: bool = True


class DownloadProgress(BaseModel):
    """Real progress reported by yt-dlp, plus a processing marker."""

    stage: ProgressStage = "downloading"
    percent: float | None = Field(default=None, ge=0, le=100)
    downloaded_bytes: int | None = Field(default=None, ge=0)
    total_bytes: int | None = Field(default=None, ge=0)
    speed_bps: float | None = Field(default=None, ge=0)
    eta_seconds: int | None = Field(default=None, ge=0)


class DownloadVideoInfo(BaseModel):
    """A small subset of the analyzed video, included in job snapshots."""

    id: str
    title: str
    channel: str | None = None
    duration_seconds: int | None = None
    thumbnail: str | None = None
    url: str


class EffectiveFormat(BaseModel):
    """What was actually produced, as measured by FFprobe when available."""

    container: DownloadContainer
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    audio_bitrate_kbps: int | None = None
    channels: int | None = None
    sample_rate_hz: int | None = None
    duration_seconds: int | None = None
    transcoded: bool = False


class DownloadFile(BaseModel):
    """A completed file exposed through an opaque file id."""

    file_id: str
    display_name: str
    size_bytes: int
    content_type: str
    created_at: datetime


class DownloadError(BaseModel):
    """A safe, machine-readable failure."""

    code: str
    message: str


class PlaylistItemSnapshot(BaseModel):
    """Authoritative state of one playlist entry."""

    index: int
    video_id: str | None = None
    title: str
    url: str
    channel: str | None = None
    duration_seconds: int | None = None
    thumbnail: str | None = None
    status: PlaylistItemStatus = "pending"
    progress: DownloadProgress = Field(default_factory=DownloadProgress)
    effective: EffectiveFormat | None = None
    files: list[DownloadFile] = Field(default_factory=list)
    error: DownloadError | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None


class PlaylistCounts(BaseModel):
    """Counts that always sum to ``total``.

    ``skipped`` includes entries rejected during enumeration (for example an
    entry without a usable video id) as well as live/upcoming items. ``active``
    means analyzing, downloading, or processing.
    """

    total: int = 0
    eligible: int = 0
    completed: int = 0
    active: int = 0
    pending: int = 0
    failed: int = 0
    skipped: int = 0
    cancelled: int = 0


class PlaylistJobInfo(BaseModel):
    """Playlist-level metadata and aggregate progress."""

    id: str | None = None
    title: str
    channel: str | None = None
    thumbnail: str | None = None
    url: str
    entry_count: int
    returned_count: int
    limit: int
    counts: PlaylistCounts = Field(default_factory=PlaylistCounts)
    current_item_index: int | None = None
    current_item_id: str | None = None
    eta_seconds: int | None = None
    eta_is_estimate: bool = False
    archive_available: bool = False
    archive_partial: bool = False


class DownloadJobSnapshot(BaseModel):
    """Authoritative state of one download job."""

    job_id: str
    status: DownloadStatus
    progress: DownloadProgress = Field(default_factory=DownloadProgress)
    options: DownloadOptions
    video: DownloadVideoInfo | None = None
    effective: EffectiveFormat | None = None
    files: list[DownloadFile] = Field(default_factory=list)
    playlist: PlaylistJobInfo | None = None
    items: list[PlaylistItemSnapshot] = Field(default_factory=list)
    error: DownloadError | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    can_cancel: bool = False


class DownloadEvent(BaseModel):
    """WebSocket envelope.

    ``snapshot`` is sent on connect, ``progress`` for intermediate updates, and
    ``state`` whenever the job enters a terminal state. Every payload after the
    first is still a complete snapshot.
    """

    type: Literal["snapshot", "progress", "state", "error"]
    job: DownloadJobSnapshot | None = None
    error: DownloadError | None = None
