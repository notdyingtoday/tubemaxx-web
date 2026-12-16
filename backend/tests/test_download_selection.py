"""Tests for choosing concrete formats from an analysis response."""

import pytest

from app.core.errors import AppError
from app.services.analysis import normalize_video
from app.services.download_selection import select_audio_plan, select_video_plan
from tests.factories import video_info


def analysis(ffmpeg_available: bool = True, **overrides):
    return normalize_video(video_info(**overrides), ffmpeg_available=ffmpeg_available)


def select(media, **overrides):
    options = {
        "container": "mp4",
        "max_height": None,
        "max_fps": None,
        "ffmpeg_available": True,
    }
    options.update(overrides)
    return select_video_plan(media, **options)


def test_mp4_chooses_compatible_streams_and_audio() -> None:
    plan = select(analysis())

    assert plan.video.format_id == "137"
    assert plan.audio is not None
    assert plan.audio.format_id == "140"
    assert plan.video_action == "copy"
    assert plan.audio_action == "copy"
    assert plan.transcoded is False
    assert plan.requires_ffmpeg is True
    assert plan.expected_bytes == 80_000_000 + 3_400_000


def test_webm_prefers_vp9_and_opus() -> None:
    plan = select(analysis(), container="webm")

    assert plan.video.format_id == "248"
    assert plan.audio is not None
    assert plan.audio.format_id == "251"
    assert plan.video_action == "copy"
    assert plan.audio_action == "copy"
    assert plan.transcoded is False


def test_mkv_copies_any_codecs_but_merges_streams() -> None:
    plan = select(analysis(), container="mkv")

    assert plan.video.format_id == "137"
    assert plan.audio is not None
    assert plan.audio.format_id == "251"
    assert plan.video_action == "copy"
    assert plan.audio_action == "copy"
    assert plan.requires_ffmpeg is True


def test_resolution_cap_can_select_a_progressive_stream() -> None:
    plan = select(analysis(), max_height=720)

    assert plan.video.format_id == "22"
    assert plan.audio is None
    assert plan.video_action == "copy"
    assert plan.audio_action == "copy"
    assert plan.requires_ffmpeg is False
    assert plan.expected_bytes == 30_000_000


def test_frame_rate_cap_is_respected() -> None:
    plan = select(analysis(), max_fps=30)

    assert plan.video.format_id in {"137", "248"}
    assert plan.video.fps == 30


def test_120_fps_is_selected_only_from_a_real_120_fps_stream() -> None:
    media = analysis(
        formats=[
            {
                "format_id": "high",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "mp4a",
                "height": 1080,
                "fps": 119.88,
                "abr": 128,
            },
            {
                "format_id": "standard",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "mp4a",
                "height": 1080,
                "fps": 60,
                "abr": 128,
            },
        ]
    )

    high = select(media, max_fps=120)
    standard = select(media, max_fps=60)

    assert high.video.format_id == "high"
    assert high.video.fps == 119.88
    assert standard.video.format_id == "standard"
    assert standard.video.fps == 60


@pytest.mark.parametrize("max_fps", [24, 29])
def test_unavailable_frame_rate_is_rejected(max_fps: int) -> None:
    with pytest.raises(AppError) as excinfo:
        select(analysis(), max_fps=max_fps)

    assert excinfo.value.code == "frame_rate_unavailable"


def test_unavailable_resolution_is_rejected() -> None:
    with pytest.raises(AppError) as excinfo:
        select(analysis(), max_height=480)

    assert excinfo.value.code == "resolution_unavailable"


def test_container_must_be_reported_by_analysis() -> None:
    with pytest.raises(AppError) as excinfo:
        select(analysis(ffmpeg_available=False), container="mkv", ffmpeg_available=False)

    assert excinfo.value.code == "container_unavailable"


def test_separate_streams_require_ffmpeg() -> None:
    with pytest.raises(AppError) as excinfo:
        select(analysis(ffmpeg_available=False), ffmpeg_available=False)

    assert excinfo.value.code == "ffmpeg_unavailable"
    assert excinfo.value.status_code == 503


def test_progressive_mp4_can_be_downloaded_without_ffmpeg() -> None:
    plan = select(
        analysis(ffmpeg_available=False),
        max_height=720,
        ffmpeg_available=False,
    )

    assert plan.video.format_id == "22"
    assert plan.requires_ffmpeg is False


def audio_select(media, **overrides):
    options = {
        "container": "mp3",
        "bitrate_kbps": 128,
        "convert": True,
        "ffmpeg_available": True,
    }
    options.update(overrides)
    return select_audio_plan(media, **options)


def test_audio_conversion_uses_best_audio_only_source() -> None:
    plan = audio_select(analysis())

    assert plan.kind == "audio"
    assert plan.source.format_id == "251"
    assert plan.action == "encode"
    assert plan.bitrate_kbps == 128
    assert plan.transcoded is True
    assert plan.requires_ffmpeg is True
    assert plan.expected_bytes == 4_200_000


def test_audio_default_mp3_bitrate_uses_source_matched_target() -> None:
    plan = audio_select(analysis(), bitrate_kbps=None)

    assert plan.bitrate_kbps == 128


def test_audio_default_m4a_bitrate_does_not_exceed_source() -> None:
    plan = audio_select(analysis(), container="m4a", bitrate_kbps=None)

    assert plan.bitrate_kbps == 160


@pytest.mark.parametrize("bitrate", [128, 192, 256, 320])
def test_audio_mp3_accepts_each_standard_target(bitrate: int) -> None:
    plan = audio_select(analysis(), bitrate_kbps=bitrate)

    assert plan.container == "mp3"
    assert plan.bitrate_kbps == bitrate
    assert plan.action == "encode"
    assert plan.transcoded is True
    assert plan.requires_ffmpeg is True


def test_audio_copy_m4a_uses_compatible_aac_source_without_ffmpeg() -> None:
    plan = audio_select(
        analysis(ffmpeg_available=False),
        container="m4a",
        bitrate_kbps=None,
        convert=False,
        ffmpeg_available=False,
    )

    assert plan.source.format_id == "140"
    assert plan.action == "copy"
    assert plan.bitrate_kbps is None
    assert plan.transcoded is False
    assert plan.requires_ffmpeg is False


@pytest.mark.parametrize("container", ["mp3", "flac"])
def test_audio_copy_rejects_incompatible_source(container: str) -> None:
    with pytest.raises(AppError) as excinfo:
        audio_select(
            analysis(),
            container=container,
            bitrate_kbps=None,
            convert=False,
        )

    assert excinfo.value.code == "conversion_required"
    assert excinfo.value.status_code == 422


def test_audio_flac_is_lossless_and_has_no_target_bitrate() -> None:
    plan = audio_select(analysis(), container="flac", bitrate_kbps=None)

    assert plan.action == "encode"
    assert plan.bitrate_kbps is None
    assert plan.transcoded is True


def test_audio_flac_rejects_a_bitrate() -> None:
    with pytest.raises(AppError) as excinfo:
        audio_select(analysis(), container="flac", bitrate_kbps=128)

    assert excinfo.value.code == "bitrate_not_applicable"


def test_audio_copy_rejects_a_bitrate() -> None:
    with pytest.raises(AppError) as excinfo:
        audio_select(
            analysis(),
            container="m4a",
            bitrate_kbps=128,
            convert=False,
        )

    assert excinfo.value.code == "bitrate_not_applicable"


def test_audio_mp3_rejects_a_nonstandard_target() -> None:
    with pytest.raises(AppError) as excinfo:
        audio_select(analysis(), bitrate_kbps=160)

    assert excinfo.value.code == "bitrate_unavailable"
    assert excinfo.value.status_code == 422


def test_audio_m4a_bitrate_above_source_is_rejected() -> None:
    with pytest.raises(AppError) as excinfo:
        audio_select(analysis(), container="m4a", bitrate_kbps=192)

    assert excinfo.value.code == "bitrate_unavailable"


def test_audio_m4a_rejects_a_target_not_offered_for_the_source() -> None:
    with pytest.raises(AppError) as excinfo:
        audio_select(analysis(), container="m4a", bitrate_kbps=100)

    assert excinfo.value.code == "bitrate_unavailable"


def test_audio_m4a_accepts_a_source_matched_target() -> None:
    plan = audio_select(analysis(), container="m4a", bitrate_kbps=128)

    assert plan.bitrate_kbps == 128
    assert plan.transcoded is True


def test_audio_conversion_requires_ffmpeg() -> None:
    with pytest.raises(AppError) as excinfo:
        audio_select(
            analysis(ffmpeg_available=False),
            ffmpeg_available=False,
        )

    assert excinfo.value.code == "ffmpeg_unavailable"
    assert excinfo.value.status_code == 503


def test_audio_only_source_is_required() -> None:
    media = analysis(
        formats=[
            {
                "format_id": "22",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "mp4a",
                "height": 720,
                "fps": 30,
                "abr": 128,
            }
        ]
    )

    with pytest.raises(AppError) as excinfo:
        audio_select(media)

    assert excinfo.value.code == "audio_unavailable"


def test_missing_video_stream_is_rejected() -> None:
    media = analysis(
        formats=[
            {
                "format_id": "140",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a",
                "abr": 128,
            }
        ]
    )

    with pytest.raises(AppError) as excinfo:
        select(media)

    assert excinfo.value.code == "no_video_format"


def test_missing_audio_stream_is_rejected() -> None:
    media = analysis(
        formats=[
            {
                "format_id": "137",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "none",
                "height": 1080,
                "fps": 30,
            }
        ]
    )

    with pytest.raises(AppError) as excinfo:
        select(media)

    assert excinfo.value.code == "audio_unavailable"


def test_incompatible_codecs_are_marked_for_conversion() -> None:
    media = analysis(
        formats=[
            {
                "format_id": "248",
                "ext": "webm",
                "vcodec": "vp9",
                "acodec": "none",
                "height": 1080,
                "fps": 30,
            },
            {
                "format_id": "251",
                "ext": "webm",
                "vcodec": "none",
                "acodec": "opus",
                "abr": 160,
            },
            {
                "format_id": "18",
                "ext": "mp4",
                "vcodec": "avc1",
                "acodec": "mp4a",
                "height": 360,
                "fps": 30,
                "abr": 96,
            },
        ]
    )

    plan = select(media, container="mp4", ffmpeg_available=True)

    assert plan.video.format_id == "248"
    assert plan.audio.format_id == "251"
    assert plan.video_action == "encode"
    assert plan.audio_action == "encode"
    assert plan.transcoded is True
