"""In-memory download job manager.

Jobs are intentionally process-local. One Uvicorn worker owns the state, while
completed files live under the configured data directory and are described by
a small manifest for each job. Playlist jobs use the same executor as single
video/audio jobs and run items through a bounded worker pool.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
import shutil
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from app.config import Settings
from app.core.capabilities import issue_capability, verify_capability
from app.core.client import SlidingWindowLimiter, retry_after_header
from app.core.errors import AppError
from app.core.observability import RejectionLogger
from app.models.analysis import PlaylistAnalysis, VideoAnalysis
from app.models.download import (
    ACTIVE_ITEM_STATUSES,
    AUDIO_CONTAINERS,
    VIDEO_CONTAINERS,
    AudioContainer,
    DownloadError,
    DownloadFile,
    DownloadJobSnapshot,
    DownloadOptions,
    DownloadProgress,
    DownloadRequest,
    DownloadStatus,
    DownloadVideoInfo,
    EffectiveFormat,
    PlaylistItemSnapshot,
)
from app.services.analysis import (
    enumerate_playlist_for_download,
    normalize_video,
)
from app.services.download_executor import DownloadExecutor, ExecutedDownload
from app.services.download_selection import (
    DownloadPlan,
    select_audio_plan,
    select_video_plan,
)
from app.services.download_storage import (
    ARCHIVE_CONTENT_TYPE,
    CONTENT_TYPES,
    DOWNLOADS_ROOT_MARKER_NAME,
    ArchiveResult,
    create_zip_archive,
    downloads_root_is_managed,
    ensure_disk_space,
    is_link_like_path,
    prepare_zip_archive,
    read_manifest,
    remove_workspace,
    safe_child_path,
    write_downloads_root_marker,
    write_manifest,
    zip_archive_reservation_bytes,
)
from app.services.filenames import display_filename
from app.services.playlist_downloads import (
    aggregate_progress,
    build_playlist_items,
    build_playlist_job_info,
    playlist_counts,
)
from app.services.single_instance import SingleInstanceLock
from app.services.tools import ToolsStatus
from app.services.youtube import parse_youtube_url
from app.services.ytdlp import MediaEngine

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
ACTIVE_STATUSES = frozenset(
    {
        "queued",
        "analyzing",
        "preparing",
        "downloading",
        "processing",
        "finalizing",
        "cancelling",
    }
)
CANCELLABLE_STATUSES = frozenset(
    {"queued", "analyzing", "preparing", "downloading", "processing", "finalizing"}
)
_FILE_ID = re.compile(r"^f_[A-Za-z0-9]{16,64}$")
_JOB_WORKSPACE_NAME = re.compile(r"^dl_[0-9a-f]{32}$")
_CLEANUP_INTERVAL_SECONDS = 60
_LIVE_STATUSES = frozenset({"is_live", "is_upcoming"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _remove_link_entry(path: Path) -> None:
    """Remove a symlink or junction without touching its target."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        if os.name != "nt":
            raise
        # Windows may require rmdir() for a directory junction rather than
        # unlink(). This removes only the reparse-point entry.
        path.rmdir()


@dataclass
class _Job:
    job_id: str
    url: str
    options: DownloadOptions
    capability_digest: bytes = b""
    client_key: str = "unknown"
    status: DownloadStatus = "queued"
    progress: DownloadProgress = field(default_factory=DownloadProgress)
    video: DownloadVideoInfo | None = None
    effective: EffectiveFormat | None = None
    files: list[DownloadFile] = field(default_factory=list)
    error: DownloadError | None = None
    playlist_analysis: PlaylistAnalysis | None = None
    items: list[PlaylistItemSnapshot] = field(default_factory=list)
    raw_skipped: int = 0
    scheduled: set[int] = field(default_factory=set)
    stored_names: set[str] = field(default_factory=set)
    stored_bytes: int = 0
    reserved_bytes: int = 0
    item_reservations: dict[int, int] = field(default_factory=dict)
    storage_violation: str | None = None
    archive_result: ArchiveResult | None = None
    archive_bytes: int = 0
    archive_reserved_bytes: int = 0
    archive_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    archive_task: asyncio.Task[ArchiveResult] | None = None
    archive_requests: int = 0
    archive_generation: int = 0
    active_deliveries: int = 0
    created_at: datetime = field(default_factory=_utcnow)
    updated_at: datetime = field(default_factory=_utcnow)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    workspace: Path | None = None
    task: asyncio.Task | None = None


@dataclass(frozen=True)
class RetrievedFile:
    path: Path
    display_name: str
    content_type: str
    size_bytes: int


@dataclass(frozen=True)
class RetrievedArchive:
    path: Path
    display_name: str
    content_type: str
    size_bytes: int
    included_count: int
    skipped_count: int
    partial: bool


class DownloadManager:
    """Create jobs, run them with bounded concurrency, and publish snapshots."""

    def __init__(
        self,
        settings: Settings,
        media_engine: MediaEngine,
        tools: ToolsStatus,
        executor: DownloadExecutor,
    ) -> None:
        self._settings = settings
        self._engine = media_engine
        self._tools = tools
        self._executor = executor
        self._jobs: dict[str, _Job] = {}
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)
        self._semaphore = asyncio.Semaphore(settings.download_concurrency)
        self._archive_semaphore = asyncio.Semaphore(settings.archive_max_concurrent)
        self._tasks: set[asyncio.Task] = set()
        self._archive_tasks: set[asyncio.Task[ArchiveResult]] = set()
        self._cleanup_task: asyncio.Task | None = None
        self._closing = False
        self._used_bytes = 0
        self._reserved_bytes = 0
        self._active_workspace_bytes: dict[str, int] = {}
        self._client_limits = SlidingWindowLimiter(
            settings.client_download_requests,
            settings.client_rate_window_seconds,
            max_keys=settings.client_max_tracked_keys,
        )
        self._global_limits = SlidingWindowLimiter(
            settings.download_global_requests,
            settings.client_rate_window_seconds,
            max_keys=1,
        )
        self._client_created: dict[str, deque[float]] = {}
        self._client_created_max_keys = settings.client_max_tracked_keys
        self._active_deliveries = 0
        self._active_deliveries_by_client: dict[str, int] = {}
        self._rejections = RejectionLogger()
        self._instance_lock = SingleInstanceLock(settings.data_dir / ".tubemax.lock")

    @property
    def downloads_dir(self) -> Path:
        return self._settings.downloads_dir

    async def startup(self) -> None:
        self._initialize_downloads_root()
        if self._settings.enforce_single_worker:
            self._instance_lock.acquire()
        try:
            verified_root = self._verified_downloads_root()
            if verified_root is None:
                logger.warning(
                    "Skipping download reconciliation: %s is not a verified "
                    "TubeMaxx downloads root; existing files will be preserved",
                    self.downloads_dir,
                )
            else:
                self._reconcile_orphan_workspaces()
            self._used_bytes = _directory_size(
                self.downloads_dir,
                {DOWNLOADS_ROOT_MARKER_NAME},
                strict=True,
            )
            self._cleanup_task = asyncio.create_task(
                self._cleanup_loop(), name="download-cleanup"
            )
        except Exception:
            self._instance_lock.release()
            raise

    def _initialize_downloads_root(self) -> None:
        """Create a new downloads root and marker, or leave an existing one alone.

        A marker is never written into a pre-existing directory, even if it is
        empty. That prevents a misconfigured ``data_dir`` from being authorized
        for cleanup merely because it happens to contain a ``downloads`` child.
        """
        root = self.downloads_dir
        if is_link_like_path(root):
            logger.warning(
                "Refusing to initialize linked download storage root: %s", root
            )
            return
        if root.exists():
            if not root.is_dir():
                logger.warning(
                    "Refusing to use non-directory download storage root: %s", root
                )
            return

        try:
            root.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            # Another process created it first. Do not authorize it.
            return

        # We created the directory, but never authorize it if something else
        # has already placed entries within it.
        try:
            if any(root.iterdir()):
                logger.warning(
                    "Refusing to mark non-empty download storage root: %s", root
                )
                return
        except OSError:
            raise
        write_downloads_root_marker(root)

    def _verified_downloads_root(self) -> Path | None:
        """Return the resolved managed root, or ``None`` if it is not safe."""
        data_dir = self._settings.data_dir
        root = self.downloads_dir
        if is_link_like_path(root):
            logger.warning("Download storage root is a link or junction: %s", root)
            return None
        try:
            resolved_data_dir = data_dir.resolve(strict=True)
            resolved_root = root.resolve(strict=True)
        except OSError:
            logger.warning("Could not resolve download storage root: %s", root)
            return None
        if (
            not resolved_root.is_dir()
            or resolved_root.parent != resolved_data_dir
            or resolved_root.name != "downloads"
        ):
            logger.warning(
                "Download storage root is outside the expected data directory: %s",
                resolved_root,
            )
            return None
        if not downloads_root_is_managed(resolved_root):
            logger.warning(
                "Download storage root has no valid marker; refusing reconciliation: %s",
                resolved_root,
            )
            return None
        return resolved_root

    async def shutdown(self) -> None:
        """Stop active work within a bounded deadline.

        Executor threads cannot be force-cancelled. If a ZIP worker has not
        exited by the deadline, its task is deliberately left pending so the
        archive semaphore, process lock, and workspace are not released while
        the thread may still be writing. Startup reconciliation removes any
        resulting workspace on the next process start.
        """
        self._closing = True
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._settings.shutdown_timeout_seconds

        tasks = list(self._tasks)
        archive_tasks = [task for task in self._archive_tasks if not task.done()]
        # Cancel both sets before waiting so an archive thread begins draining
        # while download tasks are still finishing.
        for task in (*tasks, *archive_tasks):
            task.cancel()
        pending_work = await self._wait_for_shutdown_tasks(
            tasks, deadline, "download"
        )
        pending_work = await self._wait_for_shutdown_tasks(
            archive_tasks, deadline, "archive"
        ) or pending_work

        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            try:
                await asyncio.wait_for(self._cleanup_task, timeout=1.0)
            except (asyncio.CancelledError, TimeoutError):
                pass
            self._cleanup_task = None

        for job in self._jobs.values():
            if (
                job.status not in TERMINAL_STATUSES
                and (job.task is None or job.task.done())
            ):
                self._mark_cancelled(job)
        # Keep the process lock while an executor may still be writing. The OS
        # releases it when this process exits, preventing a replacement process
        # from reconciling a workspace concurrently with the old writer.
        if not pending_work:
            self._instance_lock.release()

    @staticmethod
    async def _wait_for_shutdown_tasks(
        tasks: list[asyncio.Task],
        deadline: float,
        label: str,
    ) -> bool:
        if not tasks:
            return False
        remaining = max(0.0, deadline - asyncio.get_running_loop().time())
        if remaining <= 0:
            pending = [task for task in tasks if not task.done()]
        else:
            _, pending = await asyncio.wait(tasks, timeout=remaining)
        if pending:
            logger.warning(
                "Shutdown deadline reached with %d %s task(s) still running; "
                "leaving them for startup reconciliation",
                len(pending),
                label,
            )
            return True
        return False

    def check_global_request(self) -> None:
        retry = self._global_limits.retry_after("__global__")
        if retry:
            self._rejections.log(
                logger,
                scope="download",
                reason="global_rate",
                limit=self._settings.download_global_requests,
                retry_after=retry,
            )
            raise AppError(
                "rate_limited",
                "Too many download requests are being started. Try again shortly.",
                429,
                retry_after_header(retry),
            )

    def check_client_request(self, client_key: str) -> None:
        retry = self._client_limits.retry_after(client_key)
        if retry:
            self._rejections.log(
                logger,
                scope="download",
                reason="client_rate",
                limit=self._settings.client_download_requests,
                retry_after=retry,
            )
            raise AppError(
                "rate_limited",
                "Too many download requests. Try again shortly.",
                429,
                retry_after_header(retry),
            )

    async def create_job(
        self,
        payload: DownloadRequest,
        *,
        client_key: str = "unknown",
    ) -> tuple[DownloadJobSnapshot, str]:
        """Validate a request, schedule a job, and return its one-time capability."""
        self.check_global_request()
        self.check_client_request(client_key)
        self._check_client_storage_exhausted(client_key)
        parsed = parse_youtube_url(payload.url, require=payload.mode)
        self._validate_options(payload)
        self._check_client_quota(client_key)

        active = sum(1 for job in self._jobs.values() if job.status not in TERMINAL_STATUSES)
        if active >= self._settings.download_max_active_jobs:
            self._rejections.log(
                logger,
                scope="download",
                reason="global_active",
                limit=self._settings.download_max_active_jobs,
                retry_after=self._settings.retry_after_seconds,
            )
            raise AppError(
                "too_many_jobs",
                "Too many downloads are already in progress. Try again shortly.",
                429,
                retry_after_header(self._settings.retry_after_seconds),
            )

        client_active = sum(
            1
            for job in self._jobs.values()
            if job.client_key == client_key and job.status not in TERMINAL_STATUSES
        )
        if client_active >= self._settings.download_max_active_jobs_per_client:
            self._rejections.log(
                logger,
                scope="download",
                reason="client_active",
                limit=self._settings.download_max_active_jobs_per_client,
                retry_after=self._settings.retry_after_seconds,
            )
            raise AppError(
                "client_job_limit",
                "This client already has the maximum number of active downloads.",
                429,
                retry_after_header(self._settings.retry_after_seconds),
            )

        if (
            self._settings.download_max_total_bytes > 0
            and self._used_bytes
            + self._reserved_bytes
            + self._active_uncommitted_bytes()
            >= self._settings.download_max_total_bytes
        ):
            self._rejections.log(
                logger,
                scope="download",
                reason="global_storage",
                limit=self._settings.download_max_total_bytes,
            )
            raise AppError(
                "storage_quota_exceeded",
                "The server's download storage is full.",
                507,
            )

        # Build the replacement credential/state before touching the store, so a
        # capability-generation failure cannot delete an existing job. Every
        # admission check has passed by the time capacity is changed.
        job_id = f"dl_{secrets.token_hex(16)}"
        capability, digest = issue_capability()
        job = _Job(
            job_id=job_id,
            url=parsed.normalized_url,
            capability_digest=digest,
            client_key=client_key,
            options=DownloadOptions(
                mode=payload.mode,
                kind=payload.kind,
                container=payload.container,
                max_height=payload.max_height,
                max_fps=payload.max_fps,
                audio_bitrate=payload.audio_bitrate,
                convert=payload.convert,
            ),
        )

        # Only evict after every admission check has passed. This function is
        # synchronous and the new job is inserted immediately afterwards, so a
        # rejected request can never delete another client's retained job.
        self.cleanup_expired()
        self._ensure_retained_capacity()
        self._jobs[job_id] = job
        self._record_client_job(client_key)
        self._start(job)
        return self._snapshot(job), capability

    def _check_client_quota(self, client_key: str) -> None:
        now = time.monotonic()
        created = self._client_created.get(client_key)
        if created is None:
            return
        cutoff = now - 86400
        while created and created[0] <= cutoff:
            created.popleft()
        if not created:
            self._client_created.pop(client_key, None)
            return
        if len(created) >= self._settings.download_max_jobs_per_client_per_day:
            retry = max(1, int(created[0] + 86400 - now))
            self._rejections.log(
                logger,
                scope="download",
                reason="client_daily",
                limit=self._settings.download_max_jobs_per_client_per_day,
                retry_after=retry,
            )
            raise AppError(
                "client_daily_quota",
                "This client has reached its daily download limit.",
                429,
                retry_after_header(retry),
            )

    def _client_stored_bytes(
        self,
        client_key: str,
        *,
        exclude_job_id: str | None = None,
    ) -> int:
        total = 0
        for job in self._jobs.values():
            if job.job_id == exclude_job_id or job.client_key != client_key:
                continue
            total += (
                job.stored_bytes
                + job.reserved_bytes
                + job.archive_bytes
                + job.archive_reserved_bytes
            )
        return total + self._active_workspace_unreserved_bytes(
            client_key=client_key,
            exclude_job_id=exclude_job_id,
        )

    def _active_workspace_unreserved_bytes(
        self,
        *,
        client_key: str | None = None,
        exclude_job_id: str | None = None,
    ) -> int:
        """Measured workspace bytes beyond committed files and reservations."""
        total = 0
        for job_id, measured in self._active_workspace_bytes.items():
            job = self._jobs.get(job_id)
            if (
                job is None
                or job_id == exclude_job_id
                or (client_key is not None and job.client_key != client_key)
            ):
                continue
            # Scans include committed files and bytes covered by reservations.
            # Only their excess is new usage, avoiding duplicate accounting
            # while a transfer moves from reservation to stored bytes.
            accounted_floor = job.stored_bytes + job.reserved_bytes
            total += max(0, measured - accounted_floor)
        return total

    def _check_client_storage_exhausted(self, client_key: str) -> None:
        limit = self._settings.download_max_stored_bytes_per_client
        used = self._client_stored_bytes(client_key)
        if used < limit:
            return
        self._rejections.log(
            logger,
            scope="download",
            reason="client_storage",
            limit=limit,
        )
        raise AppError(
            "storage_quota_exceeded",
            "This client has reached its download storage limit.",
            507,
        )

    def _check_client_storage_limit(
        self,
        client_key: str,
        *,
        exclude_job_id: str,
        current_job_bytes: int,
        expected: int,
    ) -> None:
        limit = self._settings.download_max_stored_bytes_per_client
        used = self._client_stored_bytes(
            client_key,
            exclude_job_id=exclude_job_id,
        )
        if used + current_job_bytes + expected <= limit:
            return
        self._rejections.log(
            logger,
            scope="download",
            reason="client_storage",
            limit=limit,
        )
        raise AppError(
            "storage_quota_exceeded",
            "This client has reached its download storage limit.",
            507,
        )

    def _record_client_job(self, client_key: str) -> None:
        created = self._client_created.setdefault(client_key, deque())
        created.append(time.monotonic())
        if len(self._client_created) <= self._client_created_max_keys:
            return
        cutoff = time.monotonic() - 86400
        for key, hits in list(self._client_created.items()):
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if not hits:
                self._client_created.pop(key, None)
            if len(self._client_created) <= self._client_created_max_keys:
                return
        # A stream of unique keys can all have unexpired hits. Bound the map
        # anyway, evicting the least-recently inserted key first.
        while len(self._client_created) > self._client_created_max_keys:
            self._client_created.pop(next(iter(self._client_created)), None)

    def _ensure_retained_capacity(self) -> None:
        """Make room for one accepted job, or fail without mutating the store.

        All quota and admission checks have already passed when this is called.
        Candidate collection happens before any deletion so a shortfall cannot
        partially evict jobs and then reject the request.
        """
        limit = self._settings.download_max_retained_jobs
        if len(self._jobs) < limit:
            return

        candidates = sorted(
            (
                job
                for job in self._jobs.values()
                if job.status in TERMINAL_STATUSES and self._can_remove_job(job)
            ),
            key=lambda job: job.created_at,
        )
        needed = len(self._jobs) - limit + 1
        if len(candidates) < needed:
            raise AppError(
                "server_busy",
                "The download service is at capacity. Try again shortly.",
                429,
                retry_after_header(self._settings.retry_after_seconds),
            )
        for job in candidates[:needed]:
            self._remove_job(job)

    def begin_delivery(
        self,
        job_id: str,
        capability: str | None,
        *,
        client_key: str = "unknown",
    ) -> None:
        """Admit one streaming response under global and per-client caps."""
        job = self.authorize(job_id, capability)
        if self._active_deliveries >= self._settings.download_max_deliveries:
            raise AppError(
                "delivery_busy",
                "Too many files are being downloaded. Try again shortly.",
                429,
                retry_after_header(self._settings.retry_after_seconds),
            )
        if (
            self._active_deliveries_by_client.get(client_key, 0)
            >= self._settings.download_max_deliveries_per_client
        ):
            raise AppError(
                "delivery_busy",
                "Too many files are being downloaded by this client.",
                429,
                retry_after_header(self._settings.retry_after_seconds),
            )
        self._active_deliveries += 1
        self._active_deliveries_by_client[client_key] = (
            self._active_deliveries_by_client.get(client_key, 0) + 1
        )
        job.active_deliveries += 1

    def end_delivery(self, job_id: str, *, client_key: str = "unknown") -> None:
        """Release delivery capacity, including on disconnect/cancel paths."""
        self._active_deliveries = max(0, self._active_deliveries - 1)
        client_count = self._active_deliveries_by_client.get(client_key, 0) - 1
        if client_count > 0:
            self._active_deliveries_by_client[client_key] = client_count
        else:
            self._active_deliveries_by_client.pop(client_key, None)
        job = self._jobs.get(job_id)
        if job is not None and job.active_deliveries > 0:
            job.active_deliveries -= 1

    @property
    def active_deliveries(self) -> int:
        """Total file/archive responses currently streaming."""
        return self._active_deliveries

    def client_delivery_count(self, client_key: str) -> int:
        return self._active_deliveries_by_client.get(client_key, 0)

    def _can_remove_job(self, job: _Job) -> bool:
        return (
            job.status in TERMINAL_STATUSES
            and job.archive_requests == 0
            and (job.archive_task is None or job.archive_task.done())
            and job.active_deliveries == 0
            and not self._subscribers.get(job.job_id)
        )

    def _remove_job(self, job: _Job) -> bool:
        if not self._can_remove_job(job):
            return False
        self._delete_workspace(job)
        self._release_all_reservations(job)
        self._jobs.pop(job.job_id, None)
        self._subscribers.pop(job.job_id, None)
        return True

    def _delete_workspace(self, job: _Job) -> None:
        self._used_bytes = max(
            0, self._used_bytes - job.stored_bytes - job.archive_bytes
        )
        self._reserved_bytes = max(
            0, self._reserved_bytes - job.archive_reserved_bytes
        )
        remove_workspace(job.workspace)
        job.workspace = None
        job.files = []
        job.stored_names = set()
        job.stored_bytes = 0
        job.archive_bytes = 0
        job.archive_reserved_bytes = 0
        job.archive_result = None

    def _release_all_reservations(self, job: _Job) -> None:
        self._reserved_bytes = max(0, self._reserved_bytes - job.reserved_bytes)
        job.reserved_bytes = 0
        job.item_reservations.clear()

    def _reserve_archive_storage(self, job: _Job, expected: int) -> None:
        """Reserve a conservative ZIP bound against client and global caps."""
        client_limit = self._settings.download_max_stored_bytes_per_client
        client_used = self._client_stored_bytes(job.client_key)
        total_limit = self._settings.download_max_total_bytes
        if client_used + expected > client_limit:
            self._rejections.log(
                logger, scope="download", reason="client_storage", limit=client_limit
            )
            raise AppError(
                "storage_quota_exceeded",
                "This client has reached its download storage limit.",
                507,
            )
        if (
            total_limit > 0
            and self._used_bytes
            + self._reserved_bytes
            + self._active_workspace_unreserved_bytes()
            + expected
            > total_limit
        ):
            self._rejections.log(
                logger, scope="download", reason="global_storage", limit=total_limit
            )
            raise AppError(
                "storage_quota_exceeded",
                "The server's download storage is full.",
                507,
            )
        job.archive_reserved_bytes += expected
        self._reserved_bytes += expected

    def _release_archive_reservation(self, job: _Job, *, committed: int = 0) -> None:
        """Release archive reservation and commit actual bytes on success."""
        reserved = job.archive_reserved_bytes
        job.archive_reserved_bytes = 0
        self._reserved_bytes = max(0, self._reserved_bytes - reserved)
        if committed:
            job.archive_bytes = committed
            self._used_bytes += committed

    def _reserve_storage(
        self,
        job: _Job,
        expected_bytes: int | None,
        *,
        item_index: int | None = None,
    ) -> int:
        expected = max(0, expected_bytes or 0)
        job_limit = self._settings.download_max_job_bytes
        total_limit = self._settings.download_max_total_bytes
        self._check_client_storage_limit(
            job.client_key,
            exclude_job_id=job.job_id,
            current_job_bytes=job.stored_bytes + job.reserved_bytes,
            expected=expected,
        )
        if job_limit > 0 and job.stored_bytes + job.reserved_bytes + expected > job_limit:
            self._rejections.log(
                logger,
                scope="download",
                reason="job_storage",
                limit=job_limit,
            )
            raise AppError(
                "storage_quota_exceeded",
                "This download would exceed the per-job storage limit.",
                507,
            )
        if (
            total_limit > 0
            and self._used_bytes + self._reserved_bytes + expected > total_limit
        ):
            self._rejections.log(
                logger,
                scope="download",
                reason="global_storage",
                limit=total_limit,
            )
            raise AppError(
                "storage_quota_exceeded",
                "The server's download storage is full.",
                507,
            )
        if item_index is None:
            job.reserved_bytes += expected
            self._reserved_bytes += expected
        else:
            job.item_reservations[item_index] = expected
            job.reserved_bytes += expected
            self._reserved_bytes += expected
        return expected

    def _release_storage(self, job: _Job, *, item_index: int | None = None) -> None:
        if item_index is None:
            released = job.reserved_bytes
            job.reserved_bytes = 0
        else:
            released = job.item_reservations.pop(item_index, 0)
            job.reserved_bytes = max(0, job.reserved_bytes - released)
        self._reserved_bytes = max(0, self._reserved_bytes - released)

    def _commit_storage(self, job: _Job, size: int, *, item_index: int | None = None) -> None:
        if item_index is None:
            reservation = job.reserved_bytes
        else:
            reservation = job.item_reservations.get(item_index, 0)
        other_reserved = max(0, self._reserved_bytes - reservation)
        other_job_reserved = max(0, job.reserved_bytes - reservation)
        job_limit = self._settings.download_max_job_bytes
        total_limit = self._settings.download_max_total_bytes
        self._check_client_storage_limit(
            job.client_key,
            exclude_job_id=job.job_id,
            current_job_bytes=job.stored_bytes + other_job_reserved,
            expected=size,
        )
        if job_limit > 0 and job.stored_bytes + other_job_reserved + size > job_limit:
            self._rejections.log(
                logger,
                scope="download",
                reason="job_storage",
                limit=job_limit,
            )
            raise AppError(
                "storage_quota_exceeded",
                "This download would exceed the per-job storage limit.",
                507,
            )
        if total_limit > 0 and self._used_bytes + other_reserved + size > total_limit:
            self._rejections.log(
                logger,
                scope="download",
                reason="global_storage",
                limit=total_limit,
            )
            raise AppError(
                "storage_quota_exceeded",
                "The server's download storage is full.",
                507,
            )
        self._release_storage(job, item_index=item_index)
        job.stored_bytes += size
        self._used_bytes += size

    def _workspace_storage_limit(self, job: _Job) -> int | None:
        """Return the maximum payload bytes allowed in this job's workspace.

        The cap covers temporary source streams as well as final files, so it
        is deliberately conservative during FFmpeg merge/convert peaks.
        """
        caps: list[int] = []
        job_limit = self._settings.download_max_job_bytes
        total_limit = self._settings.download_max_total_bytes
        if job_limit > 0:
            caps.append(job_limit)
        if total_limit > 0:
            active_ids = set(self._active_workspace_bytes)
            active_stored = sum(
                active.stored_bytes
                for key in active_ids
                if (active := self._jobs.get(key)) is not None
            )
            non_active_used = max(0, self._used_bytes - active_stored)
            non_active_reserved = sum(
                candidate.reserved_bytes + candidate.archive_reserved_bytes
                for key, candidate in self._jobs.items()
                if key != job.job_id and key not in active_ids
            )
            other_active = sum(
                max(
                    size,
                    (active.stored_bytes + active.reserved_bytes),
                )
                for key, size in self._active_workspace_bytes.items()
                if key != job.job_id
                and (active := self._jobs.get(key)) is not None
            )
            caps.append(
                total_limit
                - non_active_used
                - non_active_reserved
                - other_active
            )
        return min(caps) if caps else None

    def _active_uncommitted_bytes(self) -> int:
        """Return workspace bytes not already included in committed storage."""
        total = 0
        committed = 0
        for key, size in self._active_workspace_bytes.items():
            measured = max(0, size)
            total += measured
            job = self._jobs.get(key)
            if job is not None:
                committed += min(measured, max(0, job.stored_bytes))
        return max(0, total - committed)

    async def _watch_storage(self, job: _Job) -> None:
        """Cancel a running download when its workspace exceeds its quota.

        yt-dlp does not always know a stream's final size. The reservation is
        therefore backed up by a polling limit so an unknown-size stream cannot
        grow without bound. Polling means a short overshoot is possible, but the
        maximum is bounded by the write rate times the configured interval.
        """
        failures = 0
        max_failures = self._settings.download_storage_watch_max_failures
        try:
            interval = self._settings.download_storage_watch_interval_seconds
            while True:
                await asyncio.sleep(interval)
                if job.status in TERMINAL_STATUSES or job.status == "cancelling":
                    return
                workspace = job.workspace
                if workspace is None:
                    self._active_workspace_bytes.pop(job.job_id, None)
                    continue
                try:
                    size = await asyncio.to_thread(
                        _directory_size,
                        workspace,
                        {"manifest.json"},
                        strict=True,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - fail closed after retries
                    failures += 1
                    logger.warning(
                        "Storage watchdog scan failed for %s (%d/%d)",
                        job.job_id,
                        failures,
                        max_failures,
                        exc_info=True,
                    )
                    if failures >= max_failures:
                        job.storage_violation = "storage_unavailable"
                        task = job.task
                        if task is not None and not task.done():
                            task.cancel()
                        return
                    continue
                failures = 0
                # Publish this job's current size before checking the aggregate
                # cap so concurrent unknown-size jobs account for each other.
                self._active_workspace_bytes[job.job_id] = size
                client_limit = self._settings.download_max_stored_bytes_per_client
                if self._client_stored_bytes(job.client_key) > client_limit:
                    job.storage_violation = "storage_quota_exceeded"
                    task = job.task
                    if task is not None and not task.done():
                        task.cancel()
                    return
                limit = self._workspace_storage_limit(job)
                if limit is None:
                    return
                current_workspace_usage = max(
                    size,
                    job.stored_bytes + job.reserved_bytes,
                )
                if current_workspace_usage > limit:
                    job.storage_violation = "storage_quota_exceeded"
                    task = job.task
                    if task is not None and not task.done():
                        task.cancel()
                    return
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - never leave enforcement silently disabled
            logger.exception("Storage watchdog failed for %s", job.job_id)
            job.storage_violation = "storage_unavailable"
            task = job.task
            if task is not None and not task.done():
                task.cancel()

    @staticmethod
    def _validate_options(payload: DownloadRequest) -> None:
        """Reject fields that do not belong to the selected media kind."""
        if payload.kind == "video":
            if payload.container not in VIDEO_CONTAINERS:
                raise AppError(
                    "invalid_container",
                    "Video downloads require mp4, webm, or mkv.",
                    422,
                )
            if payload.audio_bitrate is not None:
                raise AppError(
                    "invalid_request",
                    "Audio bitrate only applies to audio downloads.",
                    422,
                )
            if payload.convert is not True:
                raise AppError(
                    "invalid_request",
                    "The conversion toggle only applies to audio downloads.",
                    422,
                )
            return

        if payload.container not in AUDIO_CONTAINERS:
            raise AppError(
                "invalid_container",
                "Audio downloads require mp3, m4a, or flac.",
                422,
            )
        if payload.max_height is not None or payload.max_fps is not None:
            raise AppError(
                "invalid_request",
                "Resolution and frame rate only apply to video downloads.",
                422,
            )

    def get(self, job_id: str, capability: str | None) -> DownloadJobSnapshot:
        return self._snapshot(self.authorize(job_id, capability))

    async def cancel(self, job_id: str, capability: str | None) -> DownloadJobSnapshot:
        job = self.authorize(job_id, capability)
        if job.status == "cancelled":
            return self._snapshot(job)
        if job.status in {"completed", "failed"}:
            raise AppError(
                "job_not_cancellable",
                "This download has already finished.",
                409,
            )
        if job.status == "cancelling":
            return self._snapshot(job)

        job.status = "cancelling"
        job.updated_at = _utcnow()
        self._publish(job)

        task = job.task
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=10)

        if job.status == "cancelling" and (task is None or task.done()):
            self._mark_cancelled(job)
            self._publish(job)
        return self._snapshot(job)

    def subscribe(
        self,
        job_id: str,
        capability: str | None,
    ) -> asyncio.Queue[dict[str, Any]]:
        """Authorize and register a WebSocket listener, seeding the snapshot."""
        job = self.authorize(job_id, capability)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=16)
        self._subscribers[job_id].add(queue)
        queue.put_nowait(self._snapshot(job).model_dump(mode="json"))
        return queue

    def unsubscribe(self, job_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        subscribers = self._subscribers.get(job_id)
        if subscribers is None:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(job_id, None)

    def file_for(
        self,
        job_id: str,
        file_id: str,
        capability: str | None,
    ) -> RetrievedFile:
        """Authorize and resolve an opaque file id through the manifest, safely."""
        job = self.authorize(job_id, capability)
        if job.status not in TERMINAL_STATUSES:
            raise AppError(
                "job_not_complete",
                "This download is not complete yet.",
                409,
            )
        if not _FILE_ID.match(file_id) or job.workspace is None:
            raise self._file_not_found()

        manifest = read_manifest(job.workspace)
        entries = manifest.get("files") if manifest else None
        if not isinstance(entries, list):
            raise self._file_not_found()

        entry = next(
            (
                item
                for item in entries
                if isinstance(item, dict) and item.get("file_id") == file_id
            ),
            None,
        )
        if entry is None:
            raise self._file_not_found()

        stored_name = entry.get("stored_name")
        if not isinstance(stored_name, str):
            raise self._file_not_found()
        path = safe_child_path(job.workspace, stored_name)
        if path is None:
            raise self._file_not_found()

        display_name = entry.get("display_name")
        content_type = entry.get("content_type")
        size = entry.get("size_bytes")
        if not isinstance(display_name, str) or not isinstance(content_type, str):
            raise self._file_not_found()
        if not isinstance(size, int) or size < 0:
            raise self._file_not_found()
        return RetrievedFile(
            path=path,
            display_name=display_name,
            content_type=content_type,
            size_bytes=size,
        )

    async def archive_for(
        self,
        job_id: str,
        capability: str | None,
    ) -> RetrievedArchive:
        """Authorize, then create or reuse a ZIP of successful playlist files."""
        job = self.authorize(job_id, capability)
        if job.options.mode != "playlist":
            raise AppError(
                "archive_unavailable",
                "This job is not a playlist download.",
                409,
            )
        if job.status != "completed":
            raise AppError(
                "archive_unavailable",
                "The playlist archive is available only after a completed job.",
                409,
            )
        if job.workspace is None or job.playlist_analysis is None or not job.files:
            raise AppError(
                "archive_unavailable",
                "There are no completed files to include in the archive.",
                409,
            )

        # This lease covers both waiting and active requests. The worker task
        # is separate from the request task so cancelling an HTTP request cannot
        # cancel a thread that is already writing the ZIP.
        job.archive_requests += 1
        try:
            result = job.archive_result
            if result is not None and result.path.is_file():
                return self._archive_response(job, result)

            async with job.archive_lock:
                result = job.archive_result
                if result is not None and result.path.is_file():
                    return self._archive_response(job, result)
                if result is not None:
                    # The cached archive disappeared; stop accounting for it.
                    self._used_bytes = max(0, self._used_bytes - job.archive_bytes)
                    job.archive_bytes = 0
                    job.archive_result = None

                task = job.archive_task
                if task is None or task.done():
                    task = self._start_archive_worker(job)

            result = await asyncio.shield(task)
            return self._archive_response(job, result)
        finally:
            job.archive_requests = max(0, job.archive_requests - 1)

    def _start_archive_worker(self, job: _Job) -> asyncio.Task[ArchiveResult]:
        job.archive_generation += 1
        generation = job.archive_generation
        task = asyncio.create_task(
            self._archive_worker(job, generation),
            name=f"download-archive:{job.job_id}",
        )
        job.archive_task = task
        self._archive_tasks.add(task)
        task.add_done_callback(self._archive_task_done)
        return task

    def _archive_task_done(self, task: asyncio.Task[ArchiveResult]) -> None:
        self._archive_tasks.discard(task)
        with contextlib.suppress(asyncio.CancelledError, Exception):
            task.exception()

    async def _archive_worker(
        self,
        job: _Job,
        generation: int,
    ) -> ArchiveResult:
        """Generate one archive while holding capacity until its thread ends."""
        acquired = False
        generated: ArchiveResult | None = None
        try:
            try:
                async with asyncio.timeout(
                    self._settings.archive_wait_timeout_seconds
                ):
                    await self._archive_semaphore.acquire()
                acquired = True
            except TimeoutError as exc:
                raise AppError(
                    "archive_busy",
                    "Too many archives are being prepared. Try again shortly.",
                    429,
                    retry_after_header(self._settings.retry_after_seconds),
                ) from exc

            if (
                generation != job.archive_generation
                or self._jobs.get(job.job_id) is not job
                or job.status != "completed"
                or job.workspace is None
            ):
                raise AppError(
                    "archive_unavailable",
                    "The playlist archive is no longer available.",
                    409,
                )

            result = job.archive_result
            if result is not None and result.path.is_file():
                return result
            if result is not None:
                self._used_bytes = max(0, self._used_bytes - job.archive_bytes)
                job.archive_bytes = 0
                job.archive_result = None

            manifest = read_manifest(job.workspace)
            entries = manifest.get("files") if manifest else None
            if not isinstance(entries, list):
                raise AppError(
                    "archive_unavailable",
                    "There are no completed files to include in the archive.",
                    409,
                )

            # Prepare the exact sanitized names consumed by the ZIP writer.
            # The bound includes the data, both filename occurrences, both
            # headers, conservative extras/descriptors, and ZIP64 end records.
            plan = prepare_zip_archive(job.workspace, entries)
            archive_reservation = zip_archive_reservation_bytes(plan)
            self._reserve_archive_storage(job, archive_reservation)
            ensure_disk_space(
                job.workspace,
                required_bytes=archive_reservation,
                min_free_bytes=self._settings.download_min_free_bytes,
            )

            inner = asyncio.ensure_future(
                asyncio.to_thread(
                    create_zip_archive,
                    job.workspace,
                    plan,
                )
            )
            try:
                result = await asyncio.shield(inner)
            except asyncio.CancelledError:
                # Cancellation cannot stop an executor thread. Keep the
                # per-job lease and archive semaphore until it actually exits.
                await self._drain_archive_thread(inner)
                raise
            generated = result

            if (
                generation != job.archive_generation
                or self._jobs.get(job.job_id) is not job
            ):
                result.path.unlink(missing_ok=True)
                raise AppError(
                    "archive_unavailable",
                    "The playlist archive is no longer available.",
                    409,
                )
            total_limit = self._settings.download_max_total_bytes
            if result.size_bytes > job.archive_reserved_bytes or (
                total_limit > 0
                and self._used_bytes
                + self._reserved_bytes
                - job.archive_reserved_bytes
                + self._active_workspace_unreserved_bytes()
                + result.size_bytes
                > total_limit
            ) or (
                self._client_stored_bytes(job.client_key) - job.archive_reserved_bytes + result.size_bytes
                > self._settings.download_max_stored_bytes_per_client
            ):
                result.path.unlink(missing_ok=True)
                raise AppError(
                    "storage_quota_exceeded",
                    "The server's download storage cannot hold the archive.",
                    507,
                )
            self._release_archive_reservation(job, committed=result.size_bytes)
            job.archive_result = result
            generated = None
            return result
        finally:
            if generated is not None:
                with contextlib.suppress(OSError):
                    generated.path.unlink(missing_ok=True)
            if job.archive_reserved_bytes:
                self._release_archive_reservation(job)
            if job.workspace is not None:
                with contextlib.suppress(OSError):
                    (job.workspace / "archive.zip.tmp").unlink(missing_ok=True)
                    if job.archive_result is None:
                        (job.workspace / "archive.zip").unlink(missing_ok=True)
            if acquired:
                self._archive_semaphore.release()

    @staticmethod
    async def _drain_archive_thread(inner: asyncio.Future[ArchiveResult]) -> None:
        """Wait for a shielded ZIP worker without releasing it early."""
        while not inner.done():
            try:
                await asyncio.shield(inner)
            except asyncio.CancelledError:
                continue
            except Exception:  # noqa: BLE001 - the caller still re-raises cancel
                break
        if inner.done() and not inner.cancelled():
            try:
                result = inner.result()
            except Exception:  # noqa: BLE001 - failed workers leave no cache
                return
            with contextlib.suppress(OSError):
                result.path.unlink(missing_ok=True)

    def _archive_response(self, job: _Job, result: ArchiveResult) -> RetrievedArchive:
        if job.playlist_analysis is None:
            raise AppError(
                "archive_unavailable",
                "There are no completed files to include in the archive.",
                409,
            )
        counts = playlist_counts(
            job.items,
            raw_skipped=job.raw_skipped,
            entry_count=job.playlist_analysis.entry_count,
        )
        title = display_filename(
            job.playlist_analysis.title,
            job.playlist_analysis.id or job.job_id,
            "zip",
        )
        return RetrievedArchive(
            path=result.path,
            display_name=title,
            content_type=ARCHIVE_CONTENT_TYPE,
            size_bytes=result.size_bytes,
            included_count=result.included_count,
            skipped_count=result.skipped_count,
            partial=bool(counts.failed or counts.skipped or counts.cancelled),
        )

    def cleanup_expired(self) -> None:
        """Remove terminal jobs and files older than the retention window.

        Jobs with an active file response, archive build, or WebSocket listener
        are kept for the next pass so their workspace cannot disappear mid-
        response.
        """
        cutoff = time.time() - self._settings.download_retention_seconds
        for job in list(self._jobs.values()):
            if job.status not in TERMINAL_STATUSES or job.completed_at is None:
                continue
            if job.completed_at.timestamp() > cutoff:
                continue
            self._remove_job(job)

    def authorize(self, job_id: str, capability: str | None) -> _Job:
        """Return the job only for the matching, unexpired capability.

        Missing, malformed, expired, cross-job, and unknown-job requests all
        produce the same not-found error so an attacker cannot enumerate jobs.
        """
        job = self._jobs.get(job_id)
        valid = verify_capability(
            capability,
            job.capability_digest if job is not None else None,
        )
        if job is None or not valid or self._capability_expired(job):
            raise self._job_not_found()
        return job

    def _capability_expired(self, job: _Job) -> bool:
        if job.status not in TERMINAL_STATUSES or job.completed_at is None:
            return False
        cutoff = time.time() - self._settings.download_retention_seconds
        return job.completed_at.timestamp() <= cutoff

    @staticmethod
    def _job_not_found() -> AppError:
        return AppError("job_not_found", "That download job does not exist.", 404)

    @staticmethod
    def _file_not_found() -> AppError:
        return AppError("file_not_found", "That file does not exist.", 404)

    def _start(self, job: _Job) -> None:
        task = asyncio.create_task(self._run(job.job_id), name=f"download:{job.job_id}")
        job.task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, job_id: str) -> None:
        job = self._jobs.get(job_id)
        if job is None:
            return
        timeout = (
            self._settings.playlist_download_timeout_seconds
            if job.options.mode == "playlist"
            else self._settings.download_timeout_seconds
        )
        acquired = False
        watchdog: asyncio.Task | None = None
        try:
            try:
                async with asyncio.timeout(self._settings.download_queue_timeout_seconds):
                    await self._semaphore.acquire()
                acquired = True
            except TimeoutError:
                self._fail(
                    job,
                    "queue_timeout",
                    "The download queue is busy. Try again shortly.",
                )
                return

            if self._closing:
                raise asyncio.CancelledError
            watchdog = asyncio.create_task(
                self._watch_storage(job),
                name=f"download-storage-watch:{job.job_id}",
            )
            async with asyncio.timeout(timeout):
                await self._execute(job)
        except asyncio.CancelledError:
            if job.storage_violation is not None:
                message = (
                    "The download storage could not be monitored."
                    if job.storage_violation == "storage_unavailable"
                    else "The download exceeded the server's storage limit."
                )
                self._fail(
                    job,
                    job.storage_violation,
                    message,
                )
            else:
                self._mark_cancelled(job)
            raise
        except TimeoutError:
            self._fail(
                job,
                "download_timeout",
                "The download took too long and was stopped.",
            )
        except AppError as exc:
            self._fail(job, exc.code, exc.message)
        except Exception:  # noqa: BLE001 - unexpected failures must not leak details
            logger.exception("Unexpected download failure for %s", job_id)
            self._fail(job, "download_failed", "The download failed.")
        finally:
            if watchdog is not None:
                watchdog.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watchdog
            self._active_workspace_bytes.pop(job.job_id, None)
            if acquired:
                self._semaphore.release()
            self._publish(job)

    async def _execute(self, job: _Job) -> None:
        if job.options.mode == "playlist":
            await self._execute_playlist(job)
            return
        await self._execute_single(job)

    async def _execute_single(self, job: _Job) -> None:
        job.status = "analyzing"
        job.started_at = job.started_at or _utcnow()
        job.updated_at = _utcnow()
        self._publish(job)

        info = await self._engine.video_info(job.url)
        analysis = normalize_video(
            info,
            ffmpeg_available=self._tools.ffmpeg.available,
        )
        if analysis.is_live or analysis.live_status in _LIVE_STATUSES:
            raise AppError(
                "live_unsupported",
                "Live streams cannot be downloaded yet.",
                422,
            )

        job.video = DownloadVideoInfo(
            id=analysis.id,
            title=analysis.title,
            channel=analysis.channel,
            duration_seconds=analysis.duration_seconds,
            thumbnail=analysis.thumbnail,
            url=analysis.url,
        )

        plan = self._plan_for_analysis(job, analysis)
        self._reserve_storage(job, plan.expected_bytes)
        workspace = self.downloads_dir / job.job_id
        workspace.mkdir(parents=True, exist_ok=True)
        job.workspace = workspace
        ensure_disk_space(
            self._settings.data_dir,
            required_bytes=plan.expected_bytes,
            min_free_bytes=self._settings.download_min_free_bytes,
        )

        job.status = "preparing"
        job.progress = DownloadProgress(stage="preparing")
        job.updated_at = _utcnow()
        self._publish(job)

        executed = await self._executor.execute(
            plan=plan,
            workspace=workspace,
            url=job.url,
            title=analysis.title,
            duration_seconds=analysis.duration_seconds,
            on_progress=lambda progress: self._on_progress(job, progress),
        )
        self._on_progress(job, DownloadProgress(stage="finalizing"))
        self._finish(job, analysis, plan, executed)

    async def _execute_playlist(self, job: _Job) -> None:
        job.status = "analyzing"
        job.started_at = job.started_at or _utcnow()
        job.updated_at = _utcnow()
        self._publish(job)

        analysis = await enumerate_playlist_for_download(
            self._engine,
            job.url,
            limit=min(
                self._settings.playlist_entry_limit,
                self._settings.download_max_playlist_items,
            ),
        )
        job.playlist_analysis = analysis
        job.raw_skipped = analysis.skipped_entries
        job.items = build_playlist_items(analysis)

        workspace = self.downloads_dir / job.job_id
        workspace.mkdir(parents=True, exist_ok=True)
        job.workspace = workspace

        counts = playlist_counts(
            job.items,
            raw_skipped=job.raw_skipped,
            entry_count=analysis.entry_count,
        )
        if counts.eligible == 0:
            raise AppError(
                "playlist_no_eligible_items",
                "This playlist has no items that can be downloaded.",
                422,
            )

        job.status = "downloading"
        job.updated_at = _utcnow()
        self._publish(job)

        queue: asyncio.Queue[int] = asyncio.Queue()
        pending = [item.index for item in job.items if item.status == "pending"]
        for index in pending:
            queue.put_nowait(index)

        workers = min(self._settings.playlist_download_concurrency, len(pending))
        async with asyncio.TaskGroup() as group:
            for _ in range(workers):
                group.create_task(self._playlist_worker(job, queue))

        self._finalize_playlist(job)

    async def _playlist_worker(self, job: _Job, queue: asyncio.Queue[int]) -> None:
        while not self._closing and job.status not in {"cancelling", "cancelled"}:
            try:
                index = queue.get_nowait()
            except asyncio.QueueEmpty:
                return

            item = next((candidate for candidate in job.items if candidate.index == index), None)
            if item is None or not self._claim_item(job, item):
                continue

            try:
                await self._execute_playlist_item(job, item)
            except asyncio.CancelledError:
                self._cancel_item(job, item)
                raise
            except AppError as exc:
                self._fail_item(job, item, exc.code, exc.message)
            except Exception:  # noqa: BLE001 - one bad item must not stop the playlist
                logger.exception(
                    "Unexpected playlist item failure for %s item %s",
                    job.job_id,
                    item.index,
                )
                self._fail_item(
                    job,
                    item,
                    "download_failed",
                    "This playlist item could not be downloaded.",
                )

    @staticmethod
    def _claim_item(job: _Job, item: PlaylistItemSnapshot) -> bool:
        """Atomically move one pending item into the analyzing state."""
        if item.index in job.scheduled or item.status != "pending":
            return False
        job.scheduled.add(item.index)
        item.status = "analyzing"
        item.started_at = _utcnow()
        return True

    async def _execute_playlist_item(
        self,
        job: _Job,
        item: PlaylistItemSnapshot,
    ) -> None:
        item.started_at = item.started_at or _utcnow()
        job.updated_at = _utcnow()
        self._publish(job)

        info = await self._engine.video_info(item.url)
        analysis = normalize_video(
            info,
            ffmpeg_available=self._tools.ffmpeg.available,
        )
        item.video_id = analysis.id
        item.title = analysis.title
        item.channel = analysis.channel
        item.duration_seconds = analysis.duration_seconds
        item.thumbnail = analysis.thumbnail
        item.url = analysis.url

        if analysis.is_live or analysis.live_status in _LIVE_STATUSES:
            self._skip_item(
                job,
                item,
                "live_unsupported",
                "Live streams and premieres cannot be downloaded.",
            )
            return

        plan = self._plan_for_analysis(job, analysis)
        if job.workspace is None:
            raise AppError("download_failed", "The download storage was lost.", 500)

        self._reserve_storage(job, plan.expected_bytes, item_index=item.index)
        item_workspace = job.workspace / f"item-{item.index:04d}"
        item_workspace.mkdir(parents=True, exist_ok=True)
        ensure_disk_space(
            self._settings.data_dir,
            required_bytes=plan.expected_bytes,
            min_free_bytes=self._settings.download_min_free_bytes,
        )

        item.status = "analyzing"
        item.progress = DownloadProgress(stage="preparing")
        job.updated_at = _utcnow()
        self._publish(job)

        executed = await self._executor.execute(
            plan=plan,
            workspace=item_workspace,
            url=item.url,
            title=analysis.title,
            duration_seconds=analysis.duration_seconds,
            on_progress=lambda progress: self._on_item_progress(job, item, progress),
        )
        self._on_item_progress(job, item, DownloadProgress(stage="finalizing"))
        self._finish_playlist_item(job, item, analysis, plan, executed, item_workspace)

    def _plan_for_analysis(self, job: _Job, analysis: VideoAnalysis) -> DownloadPlan:
        if job.options.kind == "audio":
            return select_audio_plan(
                analysis,
                container=cast(AudioContainer, job.options.container),
                bitrate_kbps=job.options.audio_bitrate,
                convert=job.options.convert,
                ffmpeg_available=self._tools.ffmpeg.available,
            )
        return select_video_plan(
            analysis,
            container=job.options.container,
            max_height=job.options.max_height,
            max_fps=job.options.max_fps,
            ffmpeg_available=self._tools.ffmpeg.available,
        )

    def _on_progress(self, job: _Job, progress: DownloadProgress) -> None:
        if job.status in TERMINAL_STATUSES or job.status == "cancelling":
            return
        job.progress = progress
        if progress.stage in {
            "preparing",
            "downloading",
            "processing",
            "finalizing",
        }:
            job.status = progress.stage
        job.updated_at = _utcnow()
        self._publish(job)

    def _on_item_progress(
        self,
        job: _Job,
        item: PlaylistItemSnapshot,
        progress: DownloadProgress,
    ) -> None:
        if job.status in TERMINAL_STATUSES or job.status == "cancelling":
            return
        if item.status not in ACTIVE_ITEM_STATUSES:
            return
        item.progress = progress
        if progress.stage == "preparing":
            item.status = "analyzing"
        elif progress.stage in {"processing", "finalizing"}:
            item.status = "processing"
        else:
            item.status = "downloading"
        job.updated_at = _utcnow()
        self._publish(job)

    def _finish(
        self,
        job: _Job,
        analysis: VideoAnalysis,
        plan: DownloadPlan,
        executed: ExecutedDownload,
    ) -> None:
        workspace = job.workspace
        if workspace is None:
            raise AppError("download_failed", "The download storage was lost.", 500)

        try:
            resolved_workspace = workspace.resolve()
            source = executed.path.resolve()
        except OSError as exc:
            raise AppError("download_failed", "The downloaded file was not found.", 502) from exc
        if not source.is_relative_to(resolved_workspace) or not source.is_file():
            raise AppError("download_failed", "The downloaded file was not found.", 502)

        file_id = f"f_{secrets.token_hex(16)}"
        stored_name = f"{file_id}.{plan.container}"
        destination = workspace / stored_name
        if source != destination.resolve():
            shutil.move(str(source), str(destination))

        # Only final files and the manifest remain in the workspace.
        job.files = []
        job.stored_names = {stored_name}
        self._clean_partial_files(job)

        size = destination.stat().st_size
        created = _utcnow()
        file = DownloadFile(
            file_id=file_id,
            display_name=display_filename(analysis.title, analysis.id, plan.container),
            size_bytes=size,
            content_type=CONTENT_TYPES.get(plan.container, "application/octet-stream"),
            created_at=created,
        )
        job.files = [file]
        self._write_manifest(job)
        self._commit_storage(job, size)
        job.effective = self._effective(plan, executed, analysis)
        job.status = "completed"
        job.progress = DownloadProgress(
            stage="completed",
            percent=100.0,
            downloaded_bytes=size,
            total_bytes=size,
            speed_bps=None,
            eta_seconds=0,
        )
        job.completed_at = created
        job.updated_at = created
        job.error = None

    def _finish_playlist_item(
        self,
        job: _Job,
        item: PlaylistItemSnapshot,
        analysis: VideoAnalysis,
        plan: DownloadPlan,
        executed: ExecutedDownload,
        item_workspace: Path,
    ) -> None:
        if job.workspace is None:
            raise AppError("download_failed", "The download storage was lost.", 500)

        try:
            resolved_workspace = item_workspace.resolve()
            source = executed.path.resolve()
        except OSError as exc:
            raise AppError("download_failed", "The downloaded file was not found.", 502) from exc
        if not source.is_relative_to(resolved_workspace) or not source.is_file():
            raise AppError("download_failed", "The downloaded file was not found.", 502)

        file_id = f"f_{secrets.token_hex(16)}"
        stored_name = f"{file_id}.{plan.container}"
        destination = job.workspace / stored_name
        try:
            same_path = source == destination.resolve()
        except OSError:
            same_path = False
        if not same_path:
            shutil.move(str(source), str(destination))
        shutil.rmtree(item_workspace, ignore_errors=True)

        try:
            size = destination.stat().st_size
        except OSError as exc:
            with contextlib.suppress(OSError):
                destination.unlink(missing_ok=True)
            raise AppError("download_failed", "The downloaded file was not found.", 502) from exc

        created = _utcnow()
        file = DownloadFile(
            file_id=file_id,
            display_name=display_filename(analysis.title, analysis.id, plan.container),
            size_bytes=size,
            content_type=CONTENT_TYPES.get(plan.container, "application/octet-stream"),
            created_at=created,
        )
        effective = self._effective(plan, executed, analysis)
        previous_files = list(job.files)
        previous_stored_names = set(job.stored_names)
        previous_manifest = read_manifest(job.workspace)

        try:
            job.files.append(file)
            job.stored_names.add(stored_name)
            self._write_manifest(job)
            self._commit_storage(job, size, item_index=item.index)
        except BaseException:
            # Restore the manifest and in-memory state before the item worker
            # records a failure. The file is removed so it cannot be served or
            # included in a later archive without accounting.
            job.files = previous_files
            job.stored_names = previous_stored_names
            with contextlib.suppress(OSError):
                destination.unlink(missing_ok=True)
            self._restore_manifest(job.workspace, previous_manifest)
            raise

        item.files = [file]
        item.effective = effective
        item.status = "completed"
        item.progress = DownloadProgress(
            stage="completed",
            percent=100.0,
            downloaded_bytes=size,
            total_bytes=size,
            speed_bps=None,
            eta_seconds=0,
        )
        item.error = None
        item.completed_at = created
        job.updated_at = created
        self._publish(job)

    @staticmethod
    def _effective(
        plan: DownloadPlan,
        executed: ExecutedDownload,
        analysis: VideoAnalysis,
    ) -> EffectiveFormat:
        return EffectiveFormat(
            container=plan.container,
            width=executed.width,
            height=executed.height,
            fps=executed.fps,
            video_codec=executed.video_codec,
            audio_codec=executed.audio_codec,
            audio_bitrate_kbps=executed.audio_bitrate_kbps,
            channels=executed.channels,
            sample_rate_hz=executed.sample_rate_hz,
            duration_seconds=executed.duration_seconds or analysis.duration_seconds,
            transcoded=executed.transcoded,
        )

    def _finalize_playlist(self, job: _Job) -> None:
        if job.playlist_analysis is None:
            raise AppError("download_failed", "The playlist could not be analyzed.", 502)

        counts = playlist_counts(
            job.items,
            raw_skipped=job.raw_skipped,
            entry_count=job.playlist_analysis.entry_count,
        )
        ended = _utcnow()
        self._clean_partial_files(job)

        if counts.completed and not job.files:
            self._fail(
                job,
                "playlist_download_failed",
                "The completed playlist files are unavailable.",
            )
            return
        if not counts.completed and job.files:
            # A completed item and its file must agree. Do not publish an
            # unaccounted file if that invariant was broken.
            self._discard_playlist_payload(
                job,
                DownloadError(
                    code="playlist_download_failed",
                    message="None of the playlist items could be downloaded.",
                ),
            )
            job.status = "failed"
            job.error = DownloadError(
                code="playlist_download_failed",
                message="None of the playlist items could be downloaded.",
            )
            job.completed_at = ended
            job.updated_at = ended
            job.progress = self._playlist_progress(job)
            return

        if job.files:
            try:
                actual_bytes = self._validated_playlist_bytes(job)
                delta = actual_bytes - job.stored_bytes
                if delta:
                    self._used_bytes = max(0, self._used_bytes + delta)
                    job.stored_bytes = actual_bytes
                self._write_manifest(job)
            except AppError as exc:
                self._discard_playlist_payload(
                    job,
                    DownloadError(code=exc.code, message=exc.message),
                )
                self._fail(job, exc.code, exc.message)
                return
            except Exception:  # noqa: BLE001 - finalization must be terminal
                logger.exception("Playlist finalization failed for %s", job.job_id)
                failure = DownloadError(
                    code="storage_unavailable",
                    message="The playlist files could not be recorded.",
                )
                self._discard_playlist_payload(job, failure)
                self._fail(job, failure.code, failure.message)
                return
        else:
            self._delete_workspace(job)

        self._release_all_reservations(job)
        if counts.completed:
            job.status = "completed"
            job.error = None
        elif counts.failed:
            job.status = "failed"
            job.error = DownloadError(
                code="playlist_download_failed",
                message="None of the playlist items could be downloaded.",
            )
        else:
            job.status = "failed"
            job.error = DownloadError(
                code="playlist_no_eligible_items",
                message="This playlist has no items that can be downloaded.",
            )
        job.completed_at = ended
        job.updated_at = ended
        job.progress = self._playlist_progress(job)

    def _validated_playlist_bytes(self, job: _Job) -> int:
        """Validate final files and return their actual accounted size."""
        if job.workspace is None:
            raise AppError(
                "storage_unavailable",
                "The completed files are no longer available.",
                500,
            )
        total = 0
        for file in job.files:
            stored_name = self._manifest_stored_name(file)
            path = safe_child_path(job.workspace, stored_name)
            if path is None:
                raise AppError(
                    "storage_unavailable",
                    "The completed files are no longer available.",
                    500,
                )
            try:
                size = path.stat().st_size
            except OSError as exc:
                raise AppError(
                    "storage_unavailable",
                    "The completed files are no longer available.",
                    500,
                ) from exc
            if size != file.size_bytes:
                file.size_bytes = size
            total += size
        return total

    def _discard_playlist_payload(
        self,
        job: _Job,
        failure: DownloadError,
    ) -> None:
        """Drop files whose manifest/accounting cannot be trusted."""
        ended = _utcnow()
        for item in job.items:
            if item.files:
                item.files = []
                item.status = "failed"
                item.error = failure
                item.completed_at = ended
        job.files = []
        job.stored_names = set()
        self._delete_workspace(job)
        self._release_all_reservations(job)

    def _skip_item(
        self,
        job: _Job,
        item: PlaylistItemSnapshot,
        code: str,
        message: str,
    ) -> None:
        item.status = "skipped"
        item.error = DownloadError(code=code, message=message)
        item.progress = DownloadProgress(stage="processing", percent=None)
        item.completed_at = _utcnow()
        job.updated_at = _utcnow()
        self._release_storage(job, item_index=item.index)
        self._clean_item_workspace(job, item)
        self._publish(job)

    def _fail_item(
        self,
        job: _Job,
        item: PlaylistItemSnapshot,
        code: str,
        message: str,
    ) -> None:
        item.status = "failed"
        item.error = DownloadError(code=code, message=message)
        item.progress = item.progress.model_copy(
            update={"percent": None, "speed_bps": None, "eta_seconds": None}
        )
        item.completed_at = _utcnow()
        job.updated_at = _utcnow()
        self._release_storage(job, item_index=item.index)
        self._clean_item_workspace(job, item)
        self._publish(job)

    def _cancel_item(self, job: _Job, item: PlaylistItemSnapshot) -> None:
        if item.status in TERMINAL_STATUSES or item.status == "skipped":
            return
        item.status = "cancelled"
        item.progress = DownloadProgress(stage="processing", percent=None)
        item.error = None
        item.completed_at = _utcnow()
        job.updated_at = _utcnow()
        self._release_storage(job, item_index=item.index)
        self._clean_item_workspace(job, item)

    def _clean_item_workspace(self, job: _Job, item: PlaylistItemSnapshot) -> None:
        if job.workspace is None:
            return
        shutil.rmtree(job.workspace / f"item-{item.index:04d}", ignore_errors=True)

    @staticmethod
    def _manifest_stored_name(file: DownloadFile) -> str:
        return f"{file.file_id}.{Path(file.display_name).suffix.lstrip('.')}"

    def _restore_manifest(
        self,
        workspace: Path,
        previous: dict[str, Any] | None,
    ) -> None:
        """Best-effort rollback of a manifest after item finalization fails."""
        try:
            if previous is None:
                (workspace / "manifest.json").unlink(missing_ok=True)
            else:
                write_manifest(workspace, previous)
        except Exception:  # noqa: BLE001 - the terminal failure path cleans up
            logger.exception("Could not restore playlist manifest in %s", workspace)

    def _write_manifest(self, job: _Job) -> None:
        if job.workspace is None:
            return
        write_manifest(
            job.workspace,
            {
                "version": 1,
                "job_id": job.job_id,
                "mode": job.options.mode,
                "created_at": job.created_at.isoformat(),
                "files": [
                    {
                        "file_id": file.file_id,
                        "stored_name": self._manifest_stored_name(file),
                        "display_name": file.display_name,
                        "content_type": file.content_type,
                        "size_bytes": file.size_bytes,
                        "created_at": file.created_at.isoformat(),
                    }
                    for file in job.files
                ],
            },
        )

    def _clean_partial_files(self, job: _Job) -> None:
        """Remove everything except final files and the manifest."""
        if job.workspace is None:
            return
        keep = {"manifest.json", *job.stored_names}
        try:
            children = list(job.workspace.iterdir())
        except OSError:
            return
        for child in children:
            if child.name in keep:
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)

    def _playlist_progress(self, job: _Job) -> DownloadProgress:
        if job.playlist_analysis is None:
            return job.progress
        counts = playlist_counts(
            job.items,
            raw_skipped=job.raw_skipped,
            entry_count=job.playlist_analysis.entry_count,
        )
        return aggregate_progress(job.status, job.items, counts)

    def _mark_cancelled(self, job: _Job) -> None:
        if job.status in TERMINAL_STATUSES:
            return
        if job.options.mode == "playlist":
            for item in job.items:
                if item.status == "pending" or item.status in ACTIVE_ITEM_STATUSES:
                    item.status = "cancelled"
                    item.progress = DownloadProgress(stage="processing", percent=None)
                    item.error = None
                    item.completed_at = _utcnow()
            self._clean_item_dirs(job)
            self._clean_partial_files(job)
            if not job.files:
                self._delete_workspace(job)
        else:
            job.files = []
            job.stored_names = set()
            self._delete_workspace(job)
            job.progress = DownloadProgress(stage="processing", percent=None)

        self._release_all_reservations(job)
        job.status = "cancelled"
        job.completed_at = _utcnow()
        job.updated_at = job.completed_at
        job.error = None
        job.progress = self._playlist_progress(job) if job.options.mode == "playlist" else job.progress

    def _clean_item_dirs(self, job: _Job) -> None:
        if job.workspace is None:
            return
        try:
            children = list(job.workspace.iterdir())
        except OSError:
            return
        for child in children:
            if child.is_dir() and child.name.startswith("item-"):
                shutil.rmtree(child, ignore_errors=True)

    def _fail(self, job: _Job, code: str, message: str) -> None:
        if job.status in TERMINAL_STATUSES:
            return
        ended = _utcnow()
        failure = DownloadError(code=code, message=message)
        try:
            if job.options.mode == "playlist":
                for item in job.items:
                    if item.status == "pending" or item.status in ACTIVE_ITEM_STATUSES:
                        item.status = "failed"
                        item.error = failure
                        item.completed_at = ended
                self._clean_item_dirs(job)
                self._clean_partial_files(job)
                if job.files:
                    if job.workspace is None:
                        raise AppError(
                            "storage_unavailable",
                            "The download storage was lost.",
                            500,
                        )
                    try:
                        self._write_manifest(job)
                    except Exception:  # noqa: BLE001 - clean up if record fails
                        logger.exception(
                            "Failure manifest could not be written for %s",
                            job.job_id,
                        )
                        for item in job.items:
                            if item.files:
                                item.files = []
                                item.status = "failed"
                                item.error = failure
                                item.completed_at = ended
                        job.files = []
                        job.stored_names = set()
                        self._delete_workspace(job)
                else:
                    self._delete_workspace(job)
            else:
                job.files = []
                job.stored_names = set()
                self._delete_workspace(job)
        except Exception:  # noqa: BLE001 - terminal state is mandatory
            logger.exception("Download failure cleanup failed for %s", job.job_id)
            for item in job.items:
                item.files = []
                if item.status == "completed":
                    item.status = "failed"
                    item.error = failure
                    item.completed_at = ended
            job.files = []
            job.stored_names = set()
            with contextlib.suppress(Exception):
                self._delete_workspace(job)
        finally:
            job.status = "failed"
            job.completed_at = ended
            job.updated_at = ended
            job.error = failure
            with contextlib.suppress(Exception):
                self._release_all_reservations(job)
            if job.options.mode == "playlist":
                job.progress = self._playlist_progress(job)
            else:
                job.progress = job.progress.model_copy(
                    update={"percent": None, "speed_bps": None, "eta_seconds": None}
                )

    def _publish(self, job: _Job) -> None:
        snapshot = self._snapshot(job).model_dump(mode="json")
        for queue in tuple(self._subscribers.get(job.job_id, ())):
            try:
                queue.put_nowait(snapshot)
            except asyncio.QueueFull:
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(snapshot)

    def _snapshot(self, job: _Job) -> DownloadJobSnapshot:
        playlist = None
        progress = job.progress
        if job.options.mode == "playlist" and job.playlist_analysis is not None:
            playlist = build_playlist_job_info(
                job.playlist_analysis,
                items=job.items,
                raw_skipped=job.raw_skipped,
                status=job.status,
                files=job.files,
            )
            progress = self._playlist_progress(job)
            job.progress = progress

        return DownloadJobSnapshot(
            job_id=job.job_id,
            status=job.status,
            progress=progress,
            options=job.options,
            video=job.video,
            effective=job.effective,
            files=job.files,
            playlist=playlist,
            items=job.items,
            error=job.error,
            created_at=job.created_at,
            updated_at=job.updated_at,
            started_at=job.started_at,
            completed_at=job.completed_at,
            can_cancel=job.status in CANCELLABLE_STATUSES,
        )

    def _reconcile_orphan_workspaces(self) -> None:
        """Remove orphaned TubeMaxx job workspaces inside a verified root.

        Only direct children whose names exactly match the server-generated job
        id format are considered. Symlinks and junctions are unlinked as links,
        never followed. Unknown files and directories are preserved so a
        misconfigured or shared directory cannot be wiped by startup cleanup.
        """
        verified_root = self._verified_downloads_root()
        if verified_root is None:
            logger.warning(
                "Skipping orphan workspace cleanup: the downloads root is not verified"
            )
            return

        live_names = set(self._jobs)
        removed = 0
        try:
            children = list(verified_root.iterdir())
        except OSError:
            raise
        for child in children:
            if child.name in live_names or not _JOB_WORKSPACE_NAME.fullmatch(
                child.name
            ):
                continue
            try:
                if is_link_like_path(child):
                    # Remove the link entry only; never recurse into its target.
                    _remove_link_entry(child)
                    removed += 1
                    continue
                if child.is_mount():
                    logger.warning(
                        "Skipping mounted download path: %s",
                        child,
                    )
                    continue
                resolved = child.resolve(strict=True)
                if resolved.parent != verified_root:
                    logger.warning(
                        "Skipping download path outside the verified root: %s",
                        child,
                    )
                    continue
                if not child.is_dir():
                    # A regular file is not a job workspace; preserve it.
                    continue
                shutil.rmtree(child)
                removed += 1
            except OSError:
                logger.exception("Could not remove orphan download workspace %s", child)
        if removed:
            logger.info("Removed %d orphan download workspaces", removed)

    async def _cleanup_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(_CLEANUP_INTERVAL_SECONDS)
                self.cleanup_expired()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - cleanup must never kill the app
                logger.exception("Download cleanup failed")


def _directory_size(
    root: Path,
    exclude_names: set[str] | None = None,
    *,
    strict: bool = False,
) -> int:
    """Count payload bytes, optionally failing closed on an uncertain scan."""
    excluded = exclude_names or set()
    total = 0

    def ignore_error(error: OSError) -> None:
        if strict:
            raise error

    try:
        if strict and not root.is_dir():
            raise FileNotFoundError(root)
        for directory, dirnames, filenames in os.walk(
            root,
            onerror=ignore_error,
            followlinks=False,
        ):
            dirnames[:] = [
                name
                for name in dirnames
                if not (Path(directory) / name).is_symlink()
            ]
            for name in filenames:
                if name in excluded:
                    continue
                path = Path(directory) / name
                try:
                    if path.is_symlink():
                        continue
                    total += path.stat().st_size
                except FileNotFoundError:
                    continue
                except OSError:
                    if strict:
                        raise
    except OSError:
        if strict:
            raise
        return total
    return total


async def iter_download_events(
    manager: DownloadManager,
    job_id: str,
    capability: str | None,
) -> AsyncIterator[dict[str, Any]]:
    """Yield WebSocket events for an authorized job until terminal state."""
    queue = manager.subscribe(job_id, capability)
    first = True
    try:
        while True:
            snapshot = await queue.get()
            status = snapshot.get("status")
            terminal = status in TERMINAL_STATUSES
            event_type = "snapshot" if first else ("state" if terminal else "progress")
            first = False
            yield {"type": event_type, "job": snapshot}
            if terminal:
                return
    finally:
        manager.unsubscribe(job_id, queue)
