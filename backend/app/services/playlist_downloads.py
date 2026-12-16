"""Playlist item state, aggregate progress, and snapshot metadata."""

from __future__ import annotations

from app.models.analysis import PlaylistAnalysis
from app.models.download import (
    ACTIVE_ITEM_STATUSES,
    DownloadError,
    DownloadFile,
    DownloadProgress,
    PlaylistCounts,
    PlaylistItemSnapshot,
    PlaylistJobInfo,
)
from app.services.youtube import VIDEO_ID_PATTERN

_LIVE_STATUSES = frozenset({"is_live", "is_upcoming"})
_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


def build_playlist_items(analysis: PlaylistAnalysis) -> list[PlaylistItemSnapshot]:
    """Create mutable item state from flat enumeration results.

    Invalid and live/upcoming entries are retained so clients can see why they
    were skipped. Only entries with a usable video id are eligible to run.
    """
    items: list[PlaylistItemSnapshot] = []
    for entry in analysis.entries:
        canonical_url = (
            f"https://www.youtube.com/watch?v={entry.id}"
            if VIDEO_ID_PATTERN.match(entry.id)
            else entry.url
        )
        item = PlaylistItemSnapshot(
            index=entry.index,
            video_id=entry.id,
            title=entry.title,
            url=canonical_url,
            channel=entry.channel,
            duration_seconds=entry.duration_seconds,
            thumbnail=entry.thumbnail,
        )

        if not VIDEO_ID_PATTERN.match(entry.id):
            item.status = "skipped"
            item.error = DownloadError(
                code="invalid_video_id",
                message="This playlist entry has an invalid video id.",
            )
        elif (entry.live_status or "").lower() in _LIVE_STATUSES:
            item.status = "skipped"
            item.error = DownloadError(
                code="live_unsupported",
                message="Live streams and premieres cannot be downloaded.",
            )
        items.append(item)
    return items


def playlist_counts(
    items: list[PlaylistItemSnapshot],
    *,
    raw_skipped: int,
    entry_count: int | None,
) -> PlaylistCounts:
    """Count item states, including entries omitted during enumeration."""
    known = len(items) + raw_skipped
    total = max(entry_count or 0, known)
    unknown_skipped = total - known

    statuses: dict[str, int] = {}
    for item in items:
        statuses[item.status] = statuses.get(item.status, 0) + 1

    active = sum(statuses.get(status, 0) for status in ACTIVE_ITEM_STATUSES)
    skipped = statuses.get("skipped", 0) + raw_skipped + unknown_skipped
    counts = PlaylistCounts(
        total=total,
        completed=statuses.get("completed", 0),
        active=active,
        pending=statuses.get("pending", 0),
        failed=statuses.get("failed", 0),
        skipped=skipped,
        cancelled=statuses.get("cancelled", 0),
    )
    counts.eligible = max(0, counts.total - counts.skipped)
    return counts


def current_playlist_item(
    items: list[PlaylistItemSnapshot],
) -> PlaylistItemSnapshot | None:
    """Return the lowest-index active item, or the next pending item."""
    for item in items:
        if item.status in ACTIVE_ITEM_STATUSES:
            return item
    for item in items:
        if item.status == "pending":
            return item
    return None


def aggregate_progress(
    status: str,
    items: list[PlaylistItemSnapshot],
    counts: PlaylistCounts,
) -> DownloadProgress:
    """Build aggregate progress from item state and measured item progress.

    Percent is based on finished items plus each active item's measured
    fraction. Failed items count as finished, while skipped items are excluded
    from the eligible denominator. No byte total or speed is invented.
    """
    active_items = [item for item in items if item.status in ACTIVE_ITEM_STATUSES]
    downloaded = sum(
        file.size_bytes for item in items for file in item.files if item.status == "completed"
    )
    downloaded += sum(
        item.progress.downloaded_bytes or 0
        for item in active_items
        if item.progress.downloaded_bytes is not None
    )
    speeds = [
        item.progress.speed_bps
        for item in active_items
        if item.progress.speed_bps is not None
    ]

    if status in _TERMINAL_STATUSES:
        return DownloadProgress(
            stage="completed" if status == "completed" else "processing",
            percent=100.0 if counts.eligible else 0.0,
            downloaded_bytes=downloaded,
            total_bytes=None,
            speed_bps=None,
            eta_seconds=None,
        )

    finished = counts.completed + counts.failed + counts.cancelled
    active_fraction = 0.0
    for item in active_items:
        percent = item.progress.percent
        if percent is not None:
            active_fraction += min(max(percent, 0.0), 100.0) / 100.0

    percent = (
        min(100.0, ((finished + active_fraction) / counts.eligible) * 100.0)
        if counts.eligible
        else 0.0
    )
    processing_only = bool(active_items) and all(
        item.status == "processing" for item in active_items
    )
    return DownloadProgress(
        stage="processing" if processing_only else "downloading",
        percent=round(percent, 1),
        downloaded_bytes=downloaded,
        total_bytes=None,
        speed_bps=sum(speeds) if speeds else None,
        eta_seconds=None,
    )


def estimate_playlist_eta(
    status: str,
    counts: PlaylistCounts,
    items: list[PlaylistItemSnapshot],
) -> tuple[int | None, bool]:
    """Estimate aggregate ETA only from at least two completed item timings."""
    if status in _TERMINAL_STATUSES:
        return 0, False

    durations = [
        (item.completed_at - item.started_at).total_seconds()
        for item in items
        if item.status == "completed"
        and item.started_at is not None
        and item.completed_at is not None
        and item.completed_at > item.started_at
    ]
    if len(durations) < 2:
        return None, False

    average = sum(durations) / len(durations)
    remaining = float(counts.pending)
    for item in items:
        if item.status in ACTIVE_ITEM_STATUSES:
            percent = item.progress.percent
            remaining += 1.0 if percent is None else max(0.0, 1.0 - percent / 100.0)
    if remaining <= 0:
        return 0, False
    return max(1, round(average * remaining)), True


def build_playlist_job_info(
    analysis: PlaylistAnalysis,
    *,
    items: list[PlaylistItemSnapshot],
    raw_skipped: int,
    status: str,
    files: list[DownloadFile],
) -> PlaylistJobInfo:
    """Build the playlist portion of an authoritative snapshot."""
    counts = playlist_counts(
        items,
        raw_skipped=raw_skipped,
        entry_count=analysis.entry_count,
    )
    current = current_playlist_item(items)
    eta_seconds, eta_is_estimate = estimate_playlist_eta(status, counts, items)
    partial = bool(counts.failed or counts.skipped or counts.cancelled)
    return PlaylistJobInfo(
        id=analysis.id or None,
        title=analysis.title,
        channel=analysis.channel,
        thumbnail=analysis.thumbnail,
        url=analysis.url,
        entry_count=counts.total,
        returned_count=len(items),
        limit=analysis.limit,
        counts=counts,
        current_item_index=current.index if current is not None else None,
        current_item_id=current.video_id if current is not None else None,
        eta_seconds=eta_seconds,
        eta_is_estimate=eta_is_estimate,
        archive_available=status == "completed" and bool(files),
        archive_partial=partial,
    )
