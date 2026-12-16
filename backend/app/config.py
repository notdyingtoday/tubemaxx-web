"""Environment-driven application configuration."""

import re
from functools import lru_cache
from ipaddress import ip_address
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.websocket import normalize_origin

BASE_DIR = Path(__file__).resolve().parents[1]

_RATE_LIMIT_PATTERN = re.compile(
    r"^(?P<number>(?:0|[1-9]\d*)(?:\.\d+)?)(?P<unit>[KMGT]?)$",
    re.IGNORECASE,
)


def _normalize_rate_limit(value: str) -> str | None:
    """Normalize a yt-dlp ``--limit-rate`` value, or reject it.

    Accepted forms are positive byte rates such as ``4M``, ``500K``, or a
    plain byte count. This is deliberately conservative: the value is passed
    directly to yt-dlp, so malformed or zero values must not reach production.
    """
    text = value.strip()
    if not text:
        return None
    match = _RATE_LIMIT_PATTERN.match(text)
    if match is None:
        raise ValueError(
            "download_rate_limit must be a positive byte rate such as 4M or 500K"
        )
    if float(match.group("number")) <= 0:
        raise ValueError(
            "download_rate_limit must be greater than zero"
        )
    unit = match.group("unit").upper()
    return f"{match.group('number')}{unit}"


def _is_loopback_address(value: str) -> bool:
    """Return whether ``value`` is a loopback IP address (never a hostname)."""
    try:
        address = ip_address(value)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return address.is_loopback


class Settings(BaseSettings):
    """Runtime settings loaded from ``TUBEMAX_*`` environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="TUBEMAX_",
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    service_name: str = "tubemax-api"
    app_version: str = "0.1.0"
    environment: Literal["development", "test", "production"] = "development"
    # None selects the environment default: Secure in production, non-Secure
    # for local development/test. Production rejects an explicit false value.
    cookie_secure: bool | None = None

    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: str = "info"

    # Executable names on PATH or absolute paths. Values are never exposed by the API.
    ytdlp_path: str = "yt-dlp"
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    tool_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    # The repository deliberately ships no "safe" FFmpeg/ffprobe minimum or
    # approved version. Production startup requires exact version strings that
    # an operator has verified against vendor/security advisories for the actual
    # deployed build. Development/test may leave these empty.
    ffmpeg_approved_versions: list[str] = Field(default_factory=list)
    ffprobe_approved_versions: list[str] = Field(default_factory=list)

    # Client identity is only taken from proxy headers when the direct peer is
    # explicitly trusted. Uvicorn must run with --no-proxy-headers so these
    # headers are inspected exactly once, by the application.
    trusted_proxy_ips: list[str] = Field(
        default_factory=lambda: ["127.0.0.1", "::1"]
    )

    # Request-body limits. Keep the Nginx client_max_body_size in sync.
    max_request_body_bytes: int = Field(default=64 * 1024, ge=1024, le=16 * 1024 * 1024)

    # Per-client request windows. These protect the expensive endpoints without
    # throttling cheap status polling or completed-file delivery.
    client_rate_window_seconds: float = Field(default=60.0, gt=0, le=3600)
    client_analysis_requests: int = Field(default=30, ge=1, le=10000)
    client_download_requests: int = Field(default=20, ge=1, le=10000)
    client_max_tracked_keys: int = Field(default=10000, ge=1, le=100000)
    # IPv6 clients are grouped for admission/storage quotas. A /64 is the
    # normal subscriber prefix; operators may choose a narrower aggregation.
    client_ipv6_prefix_length: int = Field(default=64, ge=48, le=64)
    retry_after_seconds: int = Field(default=5, ge=1, le=300)

    # Browser CORS policy. The allowlist is exact (no wildcards) and the
    # defaults are the public frontend origins. The Vite development server
    # proxies /api same-origin, so it does not need a CORS entry.
    cors_allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "https://tubemaxx.app",
            "https://www.tubemaxx.app",
        ]
    )

    # Browser WebSocket policy. The allowlist is exact (no wildcards). A missing
    # or opaque Origin is always rejected, including for non-browser clients.
    websocket_allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]
    )
    websocket_max_connections: int = Field(default=100, ge=1, le=10000)
    websocket_max_connections_per_client: int = Field(default=5, ge=1, le=1000)
    websocket_max_connections_per_job: int = Field(default=3, ge=1, le=1000)
    websocket_heartbeat_seconds: float = Field(default=30.0, ge=1.0, le=300.0)
    websocket_idle_timeout_seconds: float = Field(default=90.0, ge=2.0, le=3600.0)
    websocket_max_message_bytes: int = Field(default=4096, ge=64, le=65536)
    websocket_send_timeout_seconds: float = Field(default=10.0, ge=1.0, le=120.0)
    # Browser clients answer one heartbeat at a time. A small burst absorbs
    # scheduling jitter; the bucket refills at one token per heartbeat.
    websocket_control_burst: int = Field(default=3, ge=1, le=100)

    # Analysis limits. The playlist entry limit bounds both memory and latency.
    analysis_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    playlist_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    analysis_max_concurrency: int = Field(default=4, ge=1, le=32)
    analysis_max_concurrent_per_client: int = Field(default=1, ge=1, le=8)
    analysis_max_waiters: int = Field(default=16, ge=0, le=256)
    analysis_queue_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    analysis_global_requests: int = Field(default=60, ge=1, le=100000)
    analysis_max_requests_per_client_per_day: int = Field(
        default=500,
        ge=1,
        le=100000,
    )
    playlist_entry_limit: int = Field(default=500, ge=1, le=1000)

    # Download jobs. State is in memory, so exactly one worker is required.
    download_concurrency: int = Field(default=2, ge=1, le=8)
    download_max_active_jobs: int = Field(default=20, ge=1, le=100)
    download_max_active_jobs_per_client: int = Field(default=5, ge=1, le=100)
    download_max_deliveries: int = Field(default=20, ge=1, le=1000)
    download_max_deliveries_per_client: int = Field(default=5, ge=1, le=1000)
    download_max_jobs_per_client_per_day: int = Field(default=100, ge=1, le=10000)
    download_global_requests: int = Field(default=30, ge=1, le=100000)
    # Per-yt-dlp-invocation ingress cap. None means unlimited, which is
    # development-only; production requires an explicit positive value. A
    # per-invocation cap is not a global network or bandwidth cap.
    download_rate_limit: str | None = None
    download_max_retained_jobs: int = Field(default=200, ge=1, le=5000)
    download_queue_timeout_seconds: float = Field(default=120.0, gt=0, le=3600)
    download_timeout_seconds: float = Field(default=1800.0, gt=0, le=7200)
    playlist_download_concurrency: int = Field(default=2, ge=1, le=8)
    playlist_download_timeout_seconds: float = Field(
        default=6 * 3600.0,
        gt=0,
        le=24 * 3600,
    )
    download_max_playlist_items: int = Field(default=500, ge=1, le=1000)
    download_max_job_bytes: int = Field(default=8 * 1024**3, ge=0)
    download_max_total_bytes: int = Field(default=32 * 1024**3, ge=0)
    download_max_stored_bytes_per_client: int = Field(
        default=16 * 1024**3,
        ge=1,
    )
    download_storage_watch_interval_seconds: float = Field(
        default=0.25,
        ge=0.05,
        le=10.0,
    )
    download_storage_watch_max_failures: int = Field(default=3, ge=1, le=10)
    download_min_free_bytes: int = Field(default=512 * 1024 * 1024, ge=0)
    download_retention_seconds: int = Field(default=86400, ge=60, le=7 * 86400)
    # Keep this below systemd's TimeoutStopSec. Work that cannot finish by the
    # deadline is left for startup reconciliation rather than being deleted
    # while a thread may still be writing.
    shutdown_timeout_seconds: float = Field(default=20.0, ge=1.0, le=60.0)

    # Archive generation has its own gate so several completed playlists
    # cannot copy many gigabytes to disk at the same time.
    archive_max_concurrent: int = Field(default=2, ge=1, le=8)
    archive_wait_timeout_seconds: float = Field(default=5.0, gt=0, le=60)

    # Prevent two process-local job managers from sharing one data directory.
    enforce_single_worker: bool = True

    data_dir: Path = BASE_DIR / "data"

    @field_validator("cors_allowed_origins")
    @classmethod
    def _normalize_cors_origins(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for value in values:
            origin = normalize_origin(value)
            if origin is None:
                raise ValueError(
                    "cors_allowed_origins entries must be absolute HTTP(S) origins"
                )
            if origin not in normalized:
                normalized.append(origin)
        return normalized

    @field_validator("websocket_allowed_origins")
    @classmethod
    def _normalize_websocket_origins(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for value in values:
            origin = normalize_origin(value)
            if origin is None:
                raise ValueError(
                    "websocket_allowed_origins entries must be absolute HTTP(S) origins"
                )
            if origin not in normalized:
                normalized.append(origin)
        return normalized

    @field_validator("ffmpeg_approved_versions", "ffprobe_approved_versions")
    @classmethod
    def _normalize_approved_versions(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for value in values:
            text = value.strip()
            if text and text not in normalized:
                normalized.append(text)
        return normalized

    @field_validator("download_rate_limit")
    @classmethod
    def _normalize_download_rate_limit(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_rate_limit(value)

    @model_validator(mode="after")
    def _validate_websocket_limits(self) -> "Settings":
        if self.websocket_max_connections_per_client > self.websocket_max_connections:
            raise ValueError(
                "websocket_max_connections_per_client must not exceed the global cap"
            )
        if self.websocket_max_connections_per_job > self.websocket_max_connections:
            raise ValueError(
                "websocket_max_connections_per_job must not exceed the global cap"
            )
        if self.websocket_idle_timeout_seconds <= self.websocket_heartbeat_seconds:
            raise ValueError(
                "websocket_idle_timeout_seconds must be greater than the heartbeat"
            )
        if self.download_max_deliveries_per_client > self.download_max_deliveries:
            raise ValueError(
                "download_max_deliveries_per_client must not exceed the global cap"
            )
        if self.analysis_max_concurrent_per_client > self.analysis_max_concurrency:
            raise ValueError(
                "analysis_max_concurrent_per_client must not exceed "
                "analysis_max_concurrency"
            )
        self._validate_production_safety()
        return self

    def _validate_production_safety(self) -> None:
        """Reject production settings that weaken the deployment boundary."""
        if self.environment != "production":
            return
        if not _is_loopback_address(self.host):
            raise ValueError(
                "production host must be a loopback IP address, not a public "
                "bind address or hostname"
            )
        if not self.trusted_proxy_ips:
            raise ValueError(
                "production requires at least one trusted loopback proxy address"
            )
        if any(not _is_loopback_address(value) for value in self.trusted_proxy_ips):
            raise ValueError(
                "production trusted_proxy_ips must contain only loopback IP addresses"
            )
        if not self.enforce_single_worker:
            raise ValueError("production requires enforce_single_worker=true")
        if self.cookie_secure is False:
            raise ValueError("production capability cookies must be Secure")
        if not self.download_rate_limit:
            raise ValueError(
                "production requires TUBEMAX_DOWNLOAD_RATE_LIMIT with a "
                "positive per-download rate"
            )
        if not self.cors_allowed_origins:
            raise ValueError(
                "production requires an explicit cors_allowed_origins list"
            )
        if any(
            not origin.startswith("https://")
            for origin in self.cors_allowed_origins
        ):
            raise ValueError("production cors_allowed_origins must use https")
        if not self.websocket_allowed_origins:
            raise ValueError(
                "production requires an explicit websocket_allowed_origins list"
            )
        if any(
            not origin.startswith("https://")
            for origin in self.websocket_allowed_origins
        ):
            raise ValueError("production websocket_allowed_origins must use https")

    def validate_runtime_safety(self) -> None:
        """Re-check invariants after ``model_copy(update=...)``.

        Pydantic's ``model_copy`` intentionally skips validators, so callers
        that construct an app with copied settings must not be able to bypass
        the production checks or disable IPv6 aggregation.
        """
        if not 48 <= self.client_ipv6_prefix_length <= 64:
            raise ValueError("client_ipv6_prefix_length must be between 48 and 64")
        if self.download_rate_limit is not None:
            normalized = _normalize_rate_limit(self.download_rate_limit)
            if normalized is None:
                raise ValueError(
                    "download_rate_limit must be a positive rate when set"
                )
        self._validate_production_safety()

    @property
    def downloads_dir(self) -> Path:
        """Root for job workspaces and completed files."""
        return self.data_dir / "downloads"

    @property
    def capability_cookie_secure(self) -> bool:
        """Whether job capability cookies must carry the Secure attribute."""
        if self.environment == "production":
            return True
        return bool(self.cookie_secure)


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance."""
    return Settings()
