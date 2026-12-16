"""Tests for server-side YouTube URL validation."""

import pytest

from app.core.errors import AppError
from app.services.youtube import VIDEO_ID_PATTERN, parse_youtube_url

VIDEO_ID = "dQw4w9WgXcQ"
PLAYLIST_ID = "PLexample1234567890"


def expect_error(url: str, mode: str, code: str) -> AppError:
    with pytest.raises(AppError) as excinfo:
        parse_youtube_url(url, require=mode)
    assert excinfo.value.code == code
    return excinfo.value


@pytest.mark.parametrize(
    "url",
    [
        f"https://www.youtube.com/watch?v={VIDEO_ID}",
        f"https://youtube.com/watch?v={VIDEO_ID}&t=30s",
        f"https://m.youtube.com/watch?v={VIDEO_ID}",
        f"https://music.youtube.com/watch?v={VIDEO_ID}",
        f"https://youtu.be/{VIDEO_ID}",
        f"https://youtu.be/{VIDEO_ID}?t=10",
        f"https://www.youtube.com/shorts/{VIDEO_ID}",
        f"https://www.youtube.com/embed/{VIDEO_ID}",
        f"https://www.youtube.com/live/{VIDEO_ID}",
        f"https://www.youtube-nocookie.com/embed/{VIDEO_ID}",
        f"https://www.youtube.com/watch?v={VIDEO_ID}&list={PLAYLIST_ID}",
    ],
)
def test_video_urls_are_accepted(url: str) -> None:
    parsed = parse_youtube_url(url, require="video")

    assert parsed.video_id == VIDEO_ID
    assert parsed.normalized_url == f"https://www.youtube.com/watch?v={VIDEO_ID}"
    # Playlist parameters are dropped in video mode.
    assert parsed.playlist_id is None


@pytest.mark.parametrize(
    "url",
    [
        f"https://www.youtube.com/playlist?list={PLAYLIST_ID}",
        f"https://www.youtube.com/watch?v={VIDEO_ID}&list={PLAYLIST_ID}",
        f"https://youtu.be/{VIDEO_ID}?list={PLAYLIST_ID}",
        f"https://music.youtube.com/playlist?list={PLAYLIST_ID}",
    ],
)
def test_playlist_urls_are_accepted(url: str) -> None:
    parsed = parse_youtube_url(url, require="playlist")

    assert parsed.playlist_id == PLAYLIST_ID
    assert parsed.normalized_url == f"https://www.youtube.com/playlist?list={PLAYLIST_ID}"


def test_video_id_pattern_matches_youtube_ids() -> None:
    assert VIDEO_ID_PATTERN.match(VIDEO_ID)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "not a url",
        "youtube.com/watch?v=" + VIDEO_ID,
        "ftp://youtube.com/watch?v=" + VIDEO_ID,
        "javascript:alert(1)",
        "https://user:pass@youtube.com/watch?v=" + VIDEO_ID,
        "https://" + ("a" * 3000) + ".com",
    ],
)
def test_malformed_urls_are_rejected(url: str) -> None:
    expect_error(url, "video", "invalid_url")


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/watch?v=" + VIDEO_ID,
        "https://notyoutube.com/watch?v=" + VIDEO_ID,
        "https://youtube.com.evil.example/watch?v=" + VIDEO_ID,
        "https://evil-youtube.com/watch?v=" + VIDEO_ID,
        "https://youtube.co/watch?v=" + VIDEO_ID,
        "https://youtube.com:8443/watch?v=" + VIDEO_ID,
    ],
)
def test_unrelated_hosts_are_rejected(url: str) -> None:
    error = expect_error(url, "video", "unsupported_url")
    assert error.status_code == 400


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/",
        "https://www.youtube.com/@SomeChannel",
        "https://www.youtube.com/channel/UCabc",
        "https://www.youtube.com/results?search_query=music",
        "https://www.youtube.com/feed/subscriptions",
    ],
)
def test_unsupported_paths_are_rejected(url: str) -> None:
    expect_error(url, "video", "unsupported_url")


def test_invalid_video_id_is_rejected() -> None:
    expect_error("https://www.youtube.com/watch?v=short", "video", "invalid_video_id")


def test_missing_video_id_is_rejected_in_video_mode() -> None:
    error = expect_error(
        f"https://www.youtube.com/playlist?list={PLAYLIST_ID}",
        "video",
        "video_id_required",
    )
    assert "Playlist mode" in error.message


def test_missing_playlist_id_is_rejected_in_playlist_mode() -> None:
    error = expect_error(
        f"https://www.youtube.com/watch?v={VIDEO_ID}",
        "playlist",
        "playlist_id_required",
    )
    assert "Video mode" in error.message


def test_invalid_playlist_id_is_rejected() -> None:
    expect_error("https://www.youtube.com/playlist?list=short", "playlist", "invalid_playlist_id")


def test_video_mode_ignores_a_malformed_playlist_parameter() -> None:
    parsed = parse_youtube_url(
        f"https://www.youtube.com/watch?v={VIDEO_ID}&list=!!not-valid!!",
        require="video",
    )

    assert parsed.video_id == VIDEO_ID


def test_hostname_is_case_insensitive() -> None:
    parsed = parse_youtube_url(
        f"https://WWW.YouTube.COM/watch?v={VIDEO_ID}",
        require="video",
    )

    assert parsed.video_id == VIDEO_ID
