"""Disk-space checks, safe paths, manifests, and playlist archives."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.errors import AppError
from app.services.filenames import sanitize_filename_stem

_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_RESERVED_MEMBER_STEM = re.compile(
    r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)",
    re.IGNORECASE,
)

# A downloads root is only eligible for reconciliation after it carries this
# marker. It is written once, when TubeMaxx creates a new empty root; an
# existing directory is never authorized merely because it looks plausible.
DOWNLOADS_ROOT_MARKER_NAME = ".tubemax-downloads.json"
DOWNLOADS_ROOT_MARKER_VERSION = 1
_DOWNLOADS_ROOT_MARKER_KIND = "tubemax-downloads-root"
_DOWNLOADS_ROOT_MARKER_MAX_BYTES = 4096

CONTENT_TYPES = {
    "mp4": "video/mp4",
    "webm": "video/webm",
    "mkv": "video/x-matroska",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "flac": "audio/flac",
}
ARCHIVE_CONTENT_TYPE = "application/zip"


@dataclass(frozen=True)
class ArchiveResult:
    path: Path
    included_count: int
    skipped_count: int
    size_bytes: int


@dataclass(frozen=True)
class ArchiveMember:
    """A validated source and the exact UTF-8 ZIP member name to write."""

    source: Path
    name: str
    size_bytes: int


@dataclass(frozen=True)
class ArchivePlan:
    """Stable member list shared by ZIP reservation and generation."""

    members: tuple[ArchiveMember, ...]
    skipped_count: int


# ZIP structure bounds. A member's name appears in both the 30-byte local
# header and the 46-byte central-directory record. We reserve 64 bytes for
# each record's extra fields (larger than the ZIP64 fields emitted by
# zipfile), plus a 24-byte data descriptor allowance. End records include
# both classic EOCD and ZIP64 EOCD/locator, even when they are not required.
_ZIP_LOCAL_HEADER_BYTES = 30
_ZIP_CENTRAL_HEADER_BYTES = 46
_ZIP_MAX_EXTRA_BYTES_PER_RECORD = 64
_ZIP_MAX_DATA_DESCRIPTOR_BYTES = 24
_ZIP_END_RECORDS_BYTES = 22 + 56 + 20
_ZIP_MAX_NAME_BYTES = 0xFFFF


def is_link_like_path(path: Path) -> bool:
    """Return whether ``path`` is a symlink, junction, or unreadable entry.

    Reconciliation must fail closed: an entry whose type cannot be determined
    is treated as unsafe rather than as a directory that may be deleted.
    """
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        if is_junction is not None and is_junction():
            return True
        # Treat every Windows reparse point as unsafe, including volume mount
        # points and junctions on Python versions without Path.is_junction().
        if os.name == "nt":
            return bool(getattr(path.lstat(), "st_reparse_tag", 0))
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def downloads_root_is_managed(root: Path) -> bool:
    """Return whether ``root`` carries a valid TubeMaxx downloads marker."""
    if is_link_like_path(root):
        return False
    try:
        if not root.is_dir():
            return False
        marker = root / DOWNLOADS_ROOT_MARKER_NAME
        if is_link_like_path(marker) or not marker.is_file():
            return False
        if marker.stat().st_size > _DOWNLOADS_ROOT_MARKER_MAX_BYTES:
            return False
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False

    if not isinstance(payload, dict):
        return False
    version = payload.get("version")
    return (
        payload.get("kind") == _DOWNLOADS_ROOT_MARKER_KIND
        and isinstance(version, int)
        and not isinstance(version, bool)
        and version == DOWNLOADS_ROOT_MARKER_VERSION
    )


def write_downloads_root_marker(root: Path) -> None:
    """Write the versioned marker into a newly created, empty root.

    Callers must only use this after creating a new root. Never call it to
    authorize a pre-existing directory.
    """
    if is_link_like_path(root) or not root.is_dir():
        raise AppError(
            "storage_unavailable",
            "The download storage is not a safe managed directory.",
            500,
        )

    marker = root / DOWNLOADS_ROOT_MARKER_NAME
    temporary = root / f"{DOWNLOADS_ROOT_MARKER_NAME}.tmp"
    try:
        temporary.write_text(
            json.dumps(
                {
                    "kind": _DOWNLOADS_ROOT_MARKER_KIND,
                    "version": DOWNLOADS_ROOT_MARKER_VERSION,
                },
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, marker)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise AppError(
            "storage_unavailable",
            "The download storage could not be initialized.",
            500,
        ) from exc


def ensure_disk_space(
    path: Path,
    *,
    required_bytes: int | None,
    min_free_bytes: int,
) -> None:
    """Refuse a download when either the reserve or the estimate cannot fit."""
    path.mkdir(parents=True, exist_ok=True)
    try:
        free = shutil.disk_usage(path).free
    except OSError as exc:
        raise AppError(
            "storage_unavailable",
            "The download storage is unavailable.",
            503,
        ) from exc

    if free < min_free_bytes:
        raise AppError(
            "insufficient_disk_space",
            "The server does not have enough free disk space.",
            507,
        )
    if required_bytes is not None and required_bytes > 0:
        if free - required_bytes < min_free_bytes:
            raise AppError(
                "insufficient_disk_space",
                "The server does not have enough free disk space for this video.",
                507,
            )


def safe_child_path(root: Path, name: str) -> Path | None:
    """Resolve a stored filename inside ``root`` or return ``None``."""
    if not name or not _SAFE_NAME.match(name) or name in {".", ".."}:
        return None
    if ".." in name:
        return None
    try:
        resolved_root = root.resolve()
        candidate = (root / name).resolve()
    except (OSError, RuntimeError):
        return None
    if candidate.parent != resolved_root or not candidate.is_file():
        return None
    return candidate


def write_manifest(workspace: Path, payload: dict[str, Any]) -> None:
    """Atomically record the files exposed for a completed job."""
    manifest_path = workspace / "manifest.json"
    temporary = workspace / "manifest.json.tmp"
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary, manifest_path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise AppError(
            "storage_unavailable",
            "The completed file could not be recorded.",
            500,
        ) from exc


def read_manifest(workspace: Path) -> dict[str, Any] | None:
    """Read a manifest without exposing its path or parse details."""
    try:
        raw = (workspace / "manifest.json").read_text(encoding="utf-8")
        payload = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def remove_workspace(workspace: Path | None) -> None:
    """Best-effort cleanup of a job directory and all partial files."""
    if workspace is None:
        return
    shutil.rmtree(workspace, ignore_errors=True)


def _unique_member_name(raw: object, *, fallback: str, used: set[str]) -> str:
    text = raw if isinstance(raw, str) else ""
    base = PurePosixPath(text.replace("\\", "/")).name
    stem, dot, extension = base.rpartition(".")
    if not dot:
        stem, extension = base, ""
    safe_stem = sanitize_filename_stem(stem, fallback=fallback)
    if _RESERVED_MEMBER_STEM.match(safe_stem):
        safe_stem = fallback
    safe_extension = re.sub(r"[^A-Za-z0-9]", "", extension)[:10]
    candidate = f"{safe_stem}.{safe_extension}" if safe_extension else safe_stem
    if candidate in {".", ".."}:
        candidate = fallback

    if candidate not in used:
        used.add(candidate)
        return candidate

    stem, dot, extension = candidate.rpartition(".")
    if not dot:
        stem, extension = candidate, ""
    number = 2
    while True:
        suffix = f" ({number})"
        shortened = stem[: max(1, 120 - len(suffix))]
        name = f"{shortened}{suffix}{'.' + extension if extension else ''}"
        if name not in used:
            used.add(name)
            return name
        number += 1


def prepare_zip_archive(workspace: Path, entries: list[dict[str, Any]]) -> ArchivePlan:
    """Resolve valid files and names once for both reservation and writing."""
    members: list[ArchiveMember] = []
    skipped = 0
    used: set[str] = set()
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            skipped += 1
            continue
        stored_name = entry.get("stored_name")
        if not isinstance(stored_name, str):
            skipped += 1
            continue
        source = safe_child_path(workspace, stored_name)
        if source is None:
            skipped += 1
            continue
        try:
            size = source.stat().st_size
        except OSError:
            skipped += 1
            continue
        member_name = _unique_member_name(
            entry.get("display_name") or stored_name,
            fallback=f"item-{index}",
            used=used,
        )
        # ZipInfo's default encoding is ASCII when possible, otherwise UTF-8.
        # UTF-8 byte length is therefore the exact filename length used by the
        # archive headers (the ASCII case has the same byte count).
        name_bytes = len(member_name.encode("utf-8"))
        if name_bytes > _ZIP_MAX_NAME_BYTES:
            raise AppError(
                "archive_failed",
                "The playlist archive could not be created.",
                500,
            )
        members.append(ArchiveMember(source, member_name, size))
    return ArchivePlan(tuple(members), skipped)


def zip_archive_reservation_bytes(plan: ArchivePlan) -> int:
    """Return a conservative upper bound for the plan's ZIP representation."""
    total = _ZIP_END_RECORDS_BYTES
    for member in plan.members:
        name_bytes = len(member.name.encode("utf-8"))
        total += member.size_bytes
        total += _ZIP_LOCAL_HEADER_BYTES + name_bytes
        total += _ZIP_CENTRAL_HEADER_BYTES + name_bytes
        total += 2 * _ZIP_MAX_EXTRA_BYTES_PER_RECORD
        total += _ZIP_MAX_DATA_DESCRIPTOR_BYTES
    return total


def create_zip_archive_from_plan(
    workspace: Path,
    plan: ArchivePlan,
    *,
    archive_name: str = "archive.zip",
) -> ArchiveResult:
    """Write exactly the members that were measured for quota reservation."""
    archive_path = workspace / archive_name
    temporary = workspace / f"{archive_name}.tmp"
    temporary.unlink(missing_ok=True)
    try:
        with zipfile.ZipFile(
            temporary,
            "w",
            compression=zipfile.ZIP_STORED,
            allowZip64=True,
            strict_timestamps=False,
        ) as archive:
            for member in plan.members:
                archive.write(member.source, arcname=member.name)
        if not plan.members:
            temporary.unlink(missing_ok=True)
            raise AppError(
                "archive_unavailable",
                "There are no completed files to include in the archive.",
                409,
            )
        os.replace(temporary, archive_path)
    except AppError:
        raise
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise AppError(
            "archive_failed",
            "The playlist archive could not be created.",
            500,
        ) from exc
    except Exception:
        temporary.unlink(missing_ok=True)
        raise

    try:
        size = archive_path.stat().st_size
    except OSError as exc:
        with contextlib.suppress(OSError):
            archive_path.unlink(missing_ok=True)
        raise AppError(
            "archive_failed",
            "The playlist archive could not be created.",
            500,
        ) from exc
    return ArchiveResult(
        path=archive_path,
        included_count=len(plan.members),
        skipped_count=plan.skipped_count,
        size_bytes=size,
    )


def create_zip_archive(
    workspace: Path,
    entries: list[dict[str, Any]] | ArchivePlan,
    *,
    archive_name: str = "archive.zip",
) -> ArchiveResult:
    """Create an on-demand ZIP from manifest entries using streaming writes.

    Only regular files that resolve directly inside ``workspace`` are included.
    Member names are sanitized, never contain path separators, and are made
    unique when two items produce the same display name.
    """
    plan = (
        entries
        if isinstance(entries, ArchivePlan)
        else prepare_zip_archive(workspace, entries)
    )
    return create_zip_archive_from_plan(workspace, plan, archive_name=archive_name)

