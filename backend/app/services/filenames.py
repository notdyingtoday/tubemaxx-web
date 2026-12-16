"""Safe display filenames for completed media files.

Stored filenames are always opaque ids. Only the display name is derived from
video metadata, and that name is sanitized for Windows as well as POSIX before
it is placed in ``Content-Disposition``.
"""

from __future__ import annotations

import re
import unicodedata

_MAX_STEM_LENGTH = 120
_WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
)
_INVALID_CHARACTERS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE = re.compile(r"\s+")


def sanitize_filename_stem(value: str, *, fallback: str = "video") -> str:
    """Return a safe filename stem without an extension or path components."""
    text = unicodedata.normalize("NFKC", value or "")
    text = _INVALID_CHARACTERS.sub(" ", text)
    text = _WHITESPACE.sub(" ", text).strip(" .")
    text = text[:_MAX_STEM_LENGTH].rstrip(" .")

    if not text or text.lower() in _WINDOWS_RESERVED:
        return fallback
    return text


def display_filename(title: str, video_id: str, container: str) -> str:
    """Build a readable, bounded, sanitized output filename."""
    identifier = sanitize_filename_stem(video_id, fallback="video")
    stem = sanitize_filename_stem(f"{title} [{identifier}]", fallback="TubeMax video")
    return f"{stem}.{container}"
