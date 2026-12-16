"""Tests for yt-dlp output normalization."""

import pytest

from app.core.errors import AppError
from app.services.analysis import build_playlist, normalize_formats, normalize_video
from tests.factories import playlist_info, video_info


def test_normalize_video_metadata() -> None:
    analysis = normalize_video(video_info(), ffmpeg_available=True)

    assert analysis.kind == "video"
    assert analysis.id == "dQw4w9WgXcQ"
    assert analysis.title == "Example Video"
    assert analysis.channel == "Example Channel"
    assert analysis.duration_seconds == 213
    assert analysis.view_count == 1500000
    assert analysis.upload_date == "2009-10-25"
    assert analysis.is_live is False
    assert analysis.live_status == "not_live"
    assert analysis.thumbnail.endswith("maxresdefault.jpg")


def test_storyboards_are_excluded() -> None:
    catalog = normalize_formats(video_info(), ffmpeg_available=True)

    assert all(f.format_id != "sb0" for f in catalog.video)
    assert all(f.format_id != "sb0" for f in catalog.audio)


def test_video_and_audio_streams_are_split() -> None:
    catalog = normalize_formats(video_info(), ffmpeg_available=True)

    assert {f.format_id for f in catalog.video} == {"137", "248", "22"}
    assert {f.format_id for f in catalog.audio} == {"140", "251"}


def test_capabilities_reflect_actual_formats() -> None:
    catalog = normalize_formats(video_info(), ffmpeg_available=True)

    assert catalog.capabilities.video.resolutions == [1080, 720]
    assert catalog.capabilities.video.frame_rates == [30]
    assert catalog.capabilities.video.max_height == 1080
    assert catalog.capabilities.video.containers == ["mkv", "mp4", "webm"]
    assert catalog.capabilities.video.has_hdr is False
    assert catalog.capabilities.audio.bitrates == [160, 128, 96]
    assert catalog.capabilities.audio.mp3_bitrates == [320, 256, 192, 128]
    assert catalog.capabilities.audio.source_max_bitrate == 160
    assert catalog.capabilities.audio.channels == [2]
    assert catalog.capabilities.audio.containers == ["mp3", "m4a", "flac"]


def test_capabilities_omit_conversion_targets_without_ffmpeg() -> None:
    catalog = normalize_formats(video_info(), ffmpeg_available=False)

    assert catalog.capabilities.audio.containers == []
    assert catalog.capabilities.audio.mp3_bitrates == []
    assert catalog.capabilities.video.containers == ["mp4", "webm"]


def test_missing_optional_fields_are_tolerated() -> None:
    info = video_info(
        duration=None,
        view_count=None,
        channel=None,
        uploader=None,
        thumbnail=None,
    )

    analysis = normalize_video(info, ffmpeg_available=True)

    assert analysis.duration_seconds is None
    assert analysis.view_count is None
    assert analysis.channel is None
    assert analysis.thumbnail is None


def test_thumbnail_falls_back_to_largest_thumbnail_entry() -> None:
    info = video_info(
        thumbnail=None,
        thumbnails=[
            {"url": "small.jpg", "width": 120, "height": 90},
            {"url": "large.jpg", "width": 1280, "height": 720},
        ],
    )

    analysis = normalize_video(info, ffmpeg_available=True)

    assert analysis.thumbnail == "large.jpg"


def test_upload_date_is_ignored_when_malformed() -> None:
    analysis = normalize_video(video_info(upload_date="not-a-date"), ffmpeg_available=True)

    assert analysis.upload_date is None


def test_format_without_any_codec_is_dropped() -> None:
    info = video_info(
        formats=[
            {"format_id": "empty", "ext": "mp4", "vcodec": "none", "acodec": "none"},
            {"format_id": "251", "ext": "webm", "acodec": "opus", "abr": 160, "vcodec": "none"},
        ]
    )

    catalog = normalize_formats(info, ffmpeg_available=True)

    assert {f.format_id for f in catalog.audio} == {"251"}


def test_video_without_formats_is_rejected() -> None:
    with pytest.raises(AppError) as excinfo:
        normalize_formats(video_info(formats=[]), ffmpeg_available=True)

    assert excinfo.value.code == "no_formats"


def test_drm_protected_video_is_rejected() -> None:
    with pytest.raises(AppError) as excinfo:
        normalize_video(video_info(_has_drm=True), ffmpeg_available=True)

    assert excinfo.value.code == "drm_protected"


def test_progressive_only_source_still_reports_audio() -> None:
    info = video_info(
        formats=[
            {
                "format_id": "18",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "mp4a",
                "height": 360,
                "fps": 30,
                "abr": 96,
            }
        ]
    )

    catalog = normalize_formats(info, ffmpeg_available=True)

    assert [f.format_id for f in catalog.audio] == ["18"]
    assert catalog.audio[0].has_video is True


def test_build_playlist_reports_total_and_truncation() -> None:
    analysis = build_playlist(playlist_info(), limit=200)

    assert analysis.kind == "playlist"
    assert analysis.entry_count == 42
    assert analysis.returned_count == 3
    assert analysis.truncated is True
    assert [entry.index for entry in analysis.entries] == [1, 2, 3]
    assert analysis.entries[0].channel == "Channel A"
    assert analysis.entries[0].thumbnail.endswith("mq.jpg")


def test_build_playlist_without_total_uses_limit_for_truncation() -> None:
    analysis = build_playlist(playlist_info(playlist_count=None), limit=3)

    assert analysis.truncated is True


def test_build_playlist_not_truncated_when_all_entries_returned() -> None:
    analysis = build_playlist(playlist_info(playlist_count=3), limit=200)

    assert analysis.truncated is False


def test_build_playlist_skips_entries_without_ids() -> None:
    info = playlist_info(playlist_count=2, entries=[{"title": "no id"}, {"id": "zzz", "title": "ok"}])

    analysis = build_playlist(info, limit=200)

    assert [entry.id for entry in analysis.entries] == ["zzz"]
    assert analysis.entries[0].index == 1
    assert analysis.skipped_entries == 1
    assert analysis.truncated is False


def test_empty_playlist_is_rejected() -> None:
    with pytest.raises(AppError) as excinfo:
        build_playlist(playlist_info(entries=[]), limit=200)

    assert excinfo.value.code == "playlist_empty"


def test_playlist_entries_fall_back_to_constructed_url() -> None:
    info = playlist_info(entries=[{"id": "aaaaaaaaaaa", "title": "No url"}])

    analysis = build_playlist(info, limit=200)

    assert analysis.entries[0].url == "https://www.youtube.com/watch?v=aaaaaaaaaaa"


def test_low_resolution_fps_outlier_is_hidden() -> None:
    info = video_info(
        formats=[
            {"format_id": "1", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 1080, "fps": 30},
            {"format_id": "2", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 144, "fps": 13},
        ]
    )

    catalog = normalize_formats(info, ffmpeg_available=True)

    assert catalog.capabilities.video.frame_rates == [30]


def test_low_frame_rate_source_still_reports_its_rate() -> None:
    info = video_info(
        formats=[
            {"format_id": "1", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 360, "fps": 15},
        ]
    )

    catalog = normalize_formats(info, ffmpeg_available=True)

    assert catalog.capabilities.video.frame_rates == [15]


def test_high_frame_rate_is_reported_only_when_the_source_has_it() -> None:
    info = video_info(
        formats=[
            {
                "format_id": "high",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "none",
                "height": 1080,
                "fps": 119.88,
            },
            {
                "format_id": "standard",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "none",
                "height": 1080,
                "fps": 60,
            },
        ]
    )

    catalog = normalize_formats(info, ffmpeg_available=True)

    assert catalog.capabilities.video.frame_rates == [120, 60]
    assert catalog.capabilities.video.max_fps == 120


def test_120_fps_is_not_added_to_a_60_fps_source() -> None:
    info = video_info(
        formats=[
            {
                "format_id": "standard",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "none",
                "height": 1080,
                "fps": 60,
            },
        ]
    )

    catalog = normalize_formats(info, ffmpeg_available=True)

    assert catalog.capabilities.video.frame_rates == [60]
    assert catalog.capabilities.video.max_fps == 60


def test_m4a_targets_are_capped_at_source_quality() -> None:
    info = video_info(
        formats=[
            {
                "format_id": "251",
                "ext": "webm",
                "vcodec": "none",
                "acodec": "opus",
                "abr": 130,
                "audio_channels": 2,
            },
        ]
    )

    catalog = normalize_formats(info, ffmpeg_available=True)

    assert catalog.capabilities.audio.bitrates == [128, 96, 64]
    assert catalog.capabilities.audio.mp3_bitrates == [320, 256, 192, 128]
    assert catalog.capabilities.audio.source_max_bitrate == 130


def test_mp3_targets_remain_available_for_low_bitrate_sources() -> None:
    info = video_info(
        formats=[
            {
                "format_id": "249",
                "ext": "webm",
                "vcodec": "none",
                "acodec": "opus",
                "abr": 24,
            },
        ]
    )

    catalog = normalize_formats(info, ffmpeg_available=True)

    assert catalog.capabilities.audio.bitrates == []
    assert catalog.capabilities.audio.mp3_bitrates == [320, 256, 192, 128]
    assert catalog.capabilities.audio.source_max_bitrate == 24
