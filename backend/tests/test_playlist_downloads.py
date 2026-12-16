"""Unit tests for playlist aggregation and safe archive creation."""

from __future__ import annotations

import asyncio
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from app.core.errors import AppError
from app.models.download import DownloadFile, DownloadProgress, PlaylistItemSnapshot
from app.services.analysis import build_playlist, enumerate_playlist_for_download
from app.services.download_storage import (
    ArchiveMember,
    ArchivePlan,
    create_zip_archive,
    prepare_zip_archive,
    zip_archive_reservation_bytes,
)
from app.services.playlist_downloads import (
    aggregate_progress,
    build_playlist_items,
    build_playlist_job_info,
    estimate_playlist_eta,
    playlist_counts,
)
from tests.fakes import FakeMediaEngine
from tests.factories import playlist_info

NOW = datetime(2026, 10, 21, 12, 0, tzinfo=timezone.utc)


def item(
    index: int,
    *,
    status: str = "pending",
    percent: float | None = None,
    downloaded: int | None = None,
    speed: float | None = None,
    started: datetime | None = None,
    completed: datetime | None = None,
    files: list[DownloadFile] | None = None,
) -> PlaylistItemSnapshot:
    return PlaylistItemSnapshot(
        index=index,
        video_id=f"vid{index:08d}",
        title=f"Item {index}",
        url=f"https://www.youtube.com/watch?v=vid{index:08d}",
        status=status,
        progress=DownloadProgress(
            stage="processing" if status == "processing" else "downloading",
            percent=percent,
            downloaded_bytes=downloaded,
            speed_bps=speed,
        ),
        files=files or [],
        started_at=started,
        completed_at=completed,
    )


def test_build_items_marks_invalid_and_live_entries_skipped() -> None:
    analysis = build_playlist_items(
        build_playlist(
            playlist_info(
                playlist_count=3,
                entries=[
                    {"id": "vid00000001", "title": "Valid"},
                    {"id": "short", "title": "Invalid id"},
                    {"id": "vid00000003", "title": "Live", "live_status": "is_live"},
                ],
            ),
            limit=500,
        )
    )

    assert [entry.status for entry in analysis] == ["pending", "skipped", "skipped"]
    assert analysis[1].error.code == "invalid_video_id"
    assert analysis[2].error.code == "live_unsupported"
    assert analysis[0].url == "https://www.youtube.com/watch?v=vid00000001"


def test_counts_include_omitted_unknown_and_skipped_entries() -> None:
    items = [
        item(1, status="completed"),
        item(2, status="failed"),
        item(3, status="skipped"),
        item(4, status="pending"),
    ]

    counts = playlist_counts(items, raw_skipped=1, entry_count=7)

    assert counts.total == 7
    assert counts.skipped == 4
    assert counts.eligible == 3
    assert counts.completed == 1
    assert counts.failed == 1
    assert counts.pending == 1
    assert counts.active == 0
    assert (
        counts.completed
        + counts.active
        + counts.pending
        + counts.failed
        + counts.skipped
        + counts.cancelled
        == counts.total
    )


def test_aggregate_progress_uses_completed_and_active_measured_fraction() -> None:
    file = DownloadFile(
        file_id="f_0123456789abcdef",
        display_name="Item 1.mp4",
        size_bytes=100,
        content_type="video/mp4",
        created_at=NOW,
    )
    items = [
        item(1, status="completed", files=[file]),
        item(2, status="downloading", percent=50, downloaded=25, speed=5),
        item(3, status="pending"),
        item(4, status="skipped"),
    ]
    counts = playlist_counts(items, raw_skipped=0, entry_count=4)

    progress = aggregate_progress("downloading", items, counts)

    assert progress.percent == 50.0
    assert progress.downloaded_bytes == 125
    assert progress.total_bytes is None
    assert progress.speed_bps == 5
    assert progress.eta_seconds is None


def test_aggregate_progress_counts_failures_as_finished() -> None:
    items = [item(1, status="completed"), item(2, status="failed"), item(3, status="pending")]
    counts = playlist_counts(items, raw_skipped=0, entry_count=3)

    progress = aggregate_progress("downloading", items, counts)

    assert progress.percent == 66.7
    assert progress.downloaded_bytes == 0


def test_eta_requires_two_real_completed_timings() -> None:
    one = [item(1, status="completed", started=NOW, completed=NOW + timedelta(seconds=10))]
    counts = playlist_counts(one, raw_skipped=0, entry_count=3)
    assert estimate_playlist_eta("downloading", counts, one) == (None, False)

    two = [
        item(1, status="completed", started=NOW, completed=NOW + timedelta(seconds=10)),
        item(2, status="completed", started=NOW, completed=NOW + timedelta(seconds=10)),
        item(3, status="downloading", percent=50),
        item(4, status="pending"),
    ]
    counts = playlist_counts(two, raw_skipped=0, entry_count=4)
    assert estimate_playlist_eta("downloading", counts, two) == (15, True)

    counts = playlist_counts(two, raw_skipped=0, entry_count=4)
    assert estimate_playlist_eta("completed", counts, two) == (0, False)


def test_playlist_job_info_reports_current_item_and_archive_state() -> None:
    analysis = build_playlist(
        playlist_info(
            playlist_count=2,
            entries=[
                {"id": "vid00000001", "title": "One"},
                {"id": "vid00000002", "title": "Two"},
            ],
        ),
        limit=500,
    )
    items = build_playlist_items(analysis)
    items[0].status = "completed"
    items[1].status = "downloading"
    file = DownloadFile(
        file_id="f_0123456789abcdef",
        display_name="One.mp4",
        size_bytes=10,
        content_type="video/mp4",
        created_at=NOW,
    )

    info = build_playlist_job_info(
        analysis,
        items=items,
        raw_skipped=0,
        status="downloading",
        files=[file],
    )

    assert info.counts.total == 2
    assert info.counts.completed == 1
    assert info.counts.active == 1
    assert info.current_item_index == 2
    assert info.archive_available is False
    assert info.archive_partial is False


def test_download_enumeration_accepts_exactly_the_limit() -> None:
    engine = FakeMediaEngine()
    engine.playlist_result = playlist_info(
        playlist_count=3,
        entries=[{"id": f"vid{number:08d}"} for number in range(1, 4)],
    )

    analysis = asyncio.run(
        enumerate_playlist_for_download(engine, "https://www.youtube.com/playlist?list=PLx", limit=3)
    )

    assert analysis.returned_count == 3
    assert analysis.truncated is False
    assert engine.calls == [("playlist", "https://www.youtube.com/playlist?list=PLx", 4)]


def test_download_enumeration_rejects_oversized_playlists() -> None:
    engine = FakeMediaEngine()
    engine.playlist_result = playlist_info(
        playlist_count=4,
        entries=[{"id": f"vid{number:08d}"} for number in range(1, 4)],
    )

    with pytest.raises(AppError) as excinfo:
        asyncio.run(
            enumerate_playlist_for_download(
                engine,
                "https://www.youtube.com/playlist?list=PLx",
                limit=3,
            )
        )
    assert excinfo.value.code == "playlist_too_large"


def test_download_enumeration_counts_invalid_entries_as_skipped() -> None:
    engine = FakeMediaEngine()
    engine.playlist_result = playlist_info(
        playlist_count=3,
        entries=[{"id": "vid00000001"}, {"title": "no id"}, {"id": "vid00000003"}],
    )

    analysis = asyncio.run(
        enumerate_playlist_for_download(
            engine,
            "https://www.youtube.com/playlist?list=PLx",
            limit=500,
        )
    )

    assert analysis.returned_count == 2
    assert analysis.skipped_entries == 1
    assert analysis.truncated is False


def test_archive_includes_only_valid_files_and_deduplicates_names(tmp_path) -> None:
    first = tmp_path / "f_0123456789abcdef.mp4"
    second = tmp_path / "f_fedcba9876543210.mp4"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    entries = [
        {
            "stored_name": first.name,
            "display_name": "Same Title.mp4",
        },
        {
            "stored_name": second.name,
            "display_name": "Same Title.mp4",
        },
        {
            "stored_name": "../outside.mp4",
            "display_name": "../outside.mp4",
        },
    ]

    result = create_zip_archive(tmp_path, entries)

    assert result.included_count == 2
    assert result.skipped_count == 1
    with zipfile.ZipFile(result.path) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names)) == 2
        assert all("/" not in name and "\\" not in name for name in names)
        assert archive.read(names[0]) == b"first"
        assert archive.read(names[1]) == b"second"


def test_zip_reservation_covers_long_unicode_member_names_and_headers(tmp_path) -> None:
    source = tmp_path / "stored.bin"
    payload = b"payload"
    source.write_bytes(payload)
    display_name = "😀" * 120 + ".mp4"
    entries = [{"stored_name": source.name, "display_name": display_name}]

    plan = prepare_zip_archive(tmp_path, entries)
    reserved = zip_archive_reservation_bytes(plan)
    result = create_zip_archive(tmp_path, plan)

    with zipfile.ZipFile(result.path) as archive:
        info = archive.infolist()[0]
        encoded_name_bytes = len(info.filename.encode("utf-8"))
        assert info.filename == display_name
        assert info.flag_bits & 0x800  # ZIP filename is marked UTF-8.
        structural_minimum = (
            len(payload)
            + 30
            + encoded_name_bytes
            + 46
            + encoded_name_bytes
            + 22
        )
        assert archive.read(info) == payload

    assert reserved >= structural_minimum
    assert reserved >= result.size_bytes

    zip64_size = 0x1_0000_0000
    zip64_plan = ArchivePlan(
        (ArchiveMember(source, plan.members[0].name, zip64_size),),
        skipped_count=0,
    )
    zip64_reserved = zip_archive_reservation_bytes(zip64_plan)
    zip64_header_bound = (
        30
        + encoded_name_bytes
        + 46
        + encoded_name_bytes
        + 2 * 64
        + 24
        + 22
        + 56
        + 20
    )
    assert zip64_reserved >= zip64_size + zip64_header_bound


def test_archive_sanitizes_windows_reserved_names_and_unsafe_extensions(
    tmp_path,
) -> None:
    first = tmp_path / "f_0123456789abcdef.mp4"
    second = tmp_path / "f_fedcba9876543210.mp4"
    third = tmp_path / "f_abcdef0123456789.mp4"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    third.write_bytes(b"third")
    entries = [
        {
            "stored_name": first.name,
            "display_name": "CON.mp4",
        },
        {
            "stored_name": second.name,
            "display_name": "../../Title.mp4:evil",
        },
        {
            "stored_name": third.name,
            "display_name": "LPT1.tar.mp4",
        },
    ]

    result = create_zip_archive(tmp_path, entries)

    assert result.included_count == 3
    with zipfile.ZipFile(result.path) as archive:
        names = archive.namelist()
        assert names[0] == "item-1.mp4"
        assert names[1] == "Title.mp4evil"
        assert names[2] == "item-3.mp4"
        assert all(name.lower() != "con.mp4" for name in names)
        assert all("/" not in name and "\\" not in name for name in names)


def test_archive_with_no_valid_files_is_rejected(tmp_path) -> None:
    with pytest.raises(AppError) as excinfo:
        create_zip_archive(
            tmp_path,
            [{"stored_name": "../outside.mp4", "display_name": "../outside.mp4"}],
        )

    assert excinfo.value.code == "archive_unavailable"
    assert not (tmp_path / "archive.zip").exists()
    assert not (tmp_path / "archive.zip.tmp").exists()
