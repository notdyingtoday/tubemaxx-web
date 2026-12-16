"""Server-side validation of YouTube URLs.

The frontend validates nothing that matters; every URL is re-validated here and
only canonical URLs are ever handed to the media engine.
"""

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, urlparse

from app.core.errors import AppError

VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")
PLAYLIST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{10,100}$")

_MAX_URL_LENGTH = 2048

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_ALLOWED_HOSTS = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
        "www.youtu.be",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
    }
)

# Paths used by the different YouTube surfaces that carry a video id.
_VIDEO_PATH_PREFIXES = frozenset({"shorts", "embed", "live", "v"})
_UNSUPPORTED_PATH_PREFIXES = frozenset({"channel", "c", "user", "results", "feed"})


@dataclass(frozen=True)
class ParsedYouTubeUrl:
    """A validated URL plus the identifiers that were extracted from it."""

    normalized_url: str
    video_id: str | None
    playlist_id: str | None


def _invalid(message: str = "That does not look like a valid YouTube URL.") -> AppError:
    return AppError("invalid_url", message, 400)


def _unsupported(message: str = "Only YouTube links are supported.") -> AppError:
    return AppError("unsupported_url", message, 400)


def _query_value(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    if not values:
        return None
    value = values[0].strip()
    return value or None


def _extract_path_segments(path: str) -> list[str]:
    return [segment for segment in path.split("/") if segment]


def _extract_video_id(
    host: str, segments: list[str], query: dict[str, list[str]]
) -> str | None:
    if host in {"youtu.be", "www.youtu.be"}:
        if len(segments) != 1:
            raise _unsupported("That YouTube short link is not in a supported format.")
        return segments[0]

    if not segments:
        raise _unsupported("That YouTube link does not point to a video or playlist.")

    first = segments[0].lower()
    if first == "watch":
        return _query_value(query, "v")
    if first in _VIDEO_PATH_PREFIXES:
        if len(segments) < 2:
            raise _unsupported("That YouTube link is missing a video id.")
        return segments[1]
    if first == "playlist":
        return None
    if first.startswith("@") or first in _UNSUPPORTED_PATH_PREFIXES:
        raise _unsupported(
            "Channel and feed links are not supported. Use a video or playlist link."
        )
    raise _unsupported("That YouTube link is not in a supported format.")


def parse_youtube_url(raw: str, *, require: Literal["video", "playlist"]) -> ParsedYouTubeUrl:
    """Validate ``raw`` and return a canonical URL for the media engine.

    Raises :class:`AppError` with a machine-readable ``code`` when the URL is
    malformed, from an unrelated host, or does not contain the identifier that
    the requested mode needs.
    """
    value = (raw or "").strip()
    if not value:
        raise _invalid("Enter a YouTube video or playlist URL.")
    if len(value) > _MAX_URL_LENGTH:
        raise _invalid("That URL is too long.")

    try:
        parsed = urlparse(value)
    except ValueError as exc:  # pragma: no cover - urlparse rarely raises
        raise _invalid() from exc

    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise _invalid("Only http and https YouTube URLs are supported.")
    if parsed.username or parsed.password:
        raise _invalid("URLs containing credentials are not supported.")

    host = (parsed.hostname or "").lower().rstrip(".")
    if host not in _ALLOWED_HOSTS:
        raise _unsupported()

    try:
        port = parsed.port
    except ValueError as exc:
        raise _invalid() from exc
    if port not in (None, 80, 443):
        raise _unsupported("Non-standard ports are not supported.")

    query = parse_qs(parsed.query, keep_blank_values=True)
    segments = _extract_path_segments(parsed.path)
    video_id = _extract_video_id(host, segments, query)
    playlist_id = _query_value(query, "list")

    if video_id is not None and not VIDEO_ID_PATTERN.match(video_id):
        raise AppError("invalid_video_id", "That YouTube video id is not valid.", 400)

    if require == "video":
        if video_id is None:
            raise AppError(
                "video_id_required",
                "That link does not contain a video. Switch to Playlist mode for playlists.",
                400,
            )
        return ParsedYouTubeUrl(
            normalized_url=f"https://www.youtube.com/watch?v={video_id}",
            video_id=video_id,
            playlist_id=None,
        )

    # Playlist mode ignores any malformed or absent video id and requires a list id.
    if playlist_id is None:
        raise AppError(
            "playlist_id_required",
            "That link does not contain a playlist. Switch to Video mode for single videos.",
            400,
        )
    if not PLAYLIST_ID_PATTERN.match(playlist_id):
        raise AppError("invalid_playlist_id", "That YouTube playlist id is not valid.", 400)

    return ParsedYouTubeUrl(
        normalized_url=f"https://www.youtube.com/playlist?list={playlist_id}",
        video_id=None,
        playlist_id=playlist_id,
    )
