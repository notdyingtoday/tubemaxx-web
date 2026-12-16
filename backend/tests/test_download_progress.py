"""Tests for parsing and aggregating real yt-dlp progress output."""

from app.services.download_progress import ProgressTracker, parse_progress_line


def test_machine_readable_template_is_parsed() -> None:
    parsed = parse_progress_line(
        "__TUBEMAX_PROGRESS__|downloading|5242880|10485760|NA|1048576|5.0"
    )

    assert parsed is not None
    assert parsed.status == "downloading"
    assert parsed.percent == 50.0
    assert parsed.downloaded_bytes == 5_242_880
    assert parsed.total_bytes == 10_485_760
    assert parsed.speed_bps == 1_048_576
    assert parsed.eta_seconds == 5


def test_template_uses_estimate_when_total_is_missing() -> None:
    parsed = parse_progress_line(
        "__TUBEMAX_PROGRESS__|downloading|500|NA|1000|100|5"
    )

    assert parsed is not None
    assert parsed.total_bytes == 1000
    assert parsed.percent == 50.0


def test_finished_template_reports_one_hundred_percent() -> None:
    parsed = parse_progress_line(
        "__TUBEMAX_PROGRESS__|finished|1000|1000|NA|NA|0"
    )

    assert parsed is not None
    assert parsed.status == "finished"
    assert parsed.percent == 100.0
    assert parsed.eta_seconds == 0


def test_ordinary_download_line_is_parsed() -> None:
    parsed = parse_progress_line(
        "[download]  12.3% of ~ 10.00MiB at 1.50MiB/s ETA 00:10"
    )

    assert parsed is not None
    assert parsed.percent == 12.3
    assert parsed.total_bytes == 10_485_760
    assert parsed.speed_bps == 1_572_864
    assert parsed.eta_seconds == 10


def test_ansi_colours_are_ignored() -> None:
    parsed = parse_progress_line(
        "\x1b[0;94m[download]\x1b[0m  50.0% of 1.00MiB at 1.00MiB/s ETA 00:01"
    )

    assert parsed is not None
    assert parsed.percent == 50.0


def test_long_eta_is_parsed() -> None:
    parsed = parse_progress_line("[download] 1.0% of 1.00GiB at 1.00MiB/s ETA 01:02:03")

    assert parsed is not None
    assert parsed.eta_seconds == 3723


def test_non_progress_output_is_ignored() -> None:
    assert parse_progress_line("[youtube] Extracting URL: https://example") is None
    assert parse_progress_line("") is None
    assert parse_progress_line("[download] Destination: video.mp4") is None


def test_tracker_aggregates_multiple_streams() -> None:
    tracker = ProgressTracker([100, 100])

    first = tracker.update(0, parse_progress_line("__TUBEMAX_PROGRESS__|downloading|50|100|NA|10|5") or None)  # type: ignore[arg-type]
    assert first.percent == 25.0
    assert first.downloaded_bytes == 50

    tracker.finish_stream(0, 100)
    second = tracker.update(1, parse_progress_line("__TUBEMAX_PROGRESS__|downloading|50|100|NA|10|5") or None)  # type: ignore[arg-type]
    assert second.percent == 75.0
    assert second.downloaded_bytes == 150

    tracker.finish_stream(1, 100)
    final = tracker.processing_progress()
    assert final.stage == "processing"
    assert final.percent is None
    assert final.downloaded_bytes is None
    assert final.total_bytes is None
    assert final.speed_bps is None
    assert final.eta_seconds is None


def test_preparing_clears_stale_transfer_metrics_without_losing_aggregate_bytes() -> None:
    tracker = ProgressTracker([100, 100])
    tracker.update(
        0,
        parse_progress_line("__TUBEMAX_PROGRESS__|downloading|50|100|NA|10|5")
        or None,  # type: ignore[arg-type]
    )
    tracker.finish_stream(0, 100)

    preparing = tracker.preparing_progress()

    assert preparing.stage == "preparing"
    assert preparing.percent is None
    assert preparing.downloaded_bytes is None
    assert preparing.total_bytes is None
    assert preparing.speed_bps is None
    assert preparing.eta_seconds is None

    second = tracker.update(
        1,
        parse_progress_line("__TUBEMAX_PROGRESS__|downloading|50|100|NA|10|5")
        or None,  # type: ignore[arg-type]
    )
    # The first stream's bytes are still included; the reset was presentational.
    assert second.percent == 75.0
    assert second.downloaded_bytes == 150
    assert second.speed_bps == 10
    assert second.eta_seconds == 5


def test_finalizing_clears_transfer_metrics() -> None:
    tracker = ProgressTracker([1000])
    tracker.update(
        0,
        parse_progress_line("__TUBEMAX_PROGRESS__|downloading|250|1000|NA|100|99")
        or None,  # type: ignore[arg-type]
    )

    finalizing = tracker.finalizing_progress()

    assert finalizing.stage == "finalizing"
    assert finalizing.percent is None
    assert finalizing.downloaded_bytes is None
    assert finalizing.total_bytes is None
    assert finalizing.speed_bps is None
    assert finalizing.eta_seconds is None


def test_tracker_withholds_percent_when_any_stream_size_is_unknown() -> None:
    tracker = ProgressTracker([None, 100])

    progress = tracker.update(
        0,
        parse_progress_line("__TUBEMAX_PROGRESS__|downloading|25|NA|NA|10|NA") or None,  # type: ignore[arg-type]
    )

    assert progress.percent is None
    assert progress.downloaded_bytes == 25
    assert progress.total_bytes is None


def test_single_unknown_size_stream_can_still_report_percentage() -> None:
    tracker = ProgressTracker([None])

    progress = tracker.update(
        0,
        parse_progress_line("[download] 40.0% of ~ 10.00MiB at 1.00MiB/s ETA 00:06") or None,  # type: ignore[arg-type]
    )

    assert progress.percent == 40.0
    assert progress.total_bytes == 10_485_760


def test_eta_is_recomputed_from_aggregate_remaining_bytes() -> None:
    tracker = ProgressTracker([1000])

    progress = tracker.update(
        0,
        parse_progress_line("__TUBEMAX_PROGRESS__|downloading|250|1000|NA|100|99") or None,  # type: ignore[arg-type]
    )

    assert progress.eta_seconds == 8
