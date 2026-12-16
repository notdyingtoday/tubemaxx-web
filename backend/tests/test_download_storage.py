"""Tests for download storage safety, manifests, and filenames."""

from collections import namedtuple
from pathlib import Path

import pytest

from app.core.errors import AppError
from app.services.download_storage import (
    ensure_disk_space,
    read_manifest,
    safe_child_path,
    write_manifest,
)
from app.services.filenames import display_filename, sanitize_filename_stem

DiskUsage = namedtuple("DiskUsage", "total used free")


def test_disk_reserve_is_enforced(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        "app.services.download_storage.shutil.disk_usage",
        lambda _: DiskUsage(100, 99, 1),
    )

    with pytest.raises(AppError) as excinfo:
        ensure_disk_space(tmp_path, required_bytes=None, min_free_bytes=10)

    assert excinfo.value.code == "insufficient_disk_space"
    assert excinfo.value.status_code == 507


def test_estimated_file_must_fit_after_reserve(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        "app.services.download_storage.shutil.disk_usage",
        lambda _: DiskUsage(100, 20, 80),
    )

    with pytest.raises(AppError) as excinfo:
        ensure_disk_space(tmp_path, required_bytes=75, min_free_bytes=10)

    assert excinfo.value.code == "insufficient_disk_space"


def test_disk_check_passes_when_enough_space(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        "app.services.download_storage.shutil.disk_usage",
        lambda _: DiskUsage(100, 20, 80),
    )

    ensure_disk_space(tmp_path, required_bytes=50, min_free_bytes=10)


@pytest.mark.parametrize(
    "name",
    ["../secret", "..", "nested/file", r"nested\\file", "", ".hidden", "a" * 200],
)
def test_unsafe_stored_names_are_rejected(tmp_path, name: str) -> None:
    assert safe_child_path(tmp_path, name) is None


def test_safe_child_path_resolves_a_real_file(tmp_path) -> None:
    target = tmp_path / "f_0123456789abcdef.mp4"
    target.write_bytes(b"video")

    assert safe_child_path(tmp_path, target.name) == target.resolve()


def test_manifest_round_trip(tmp_path) -> None:
    payload = {"version": 1, "files": [{"file_id": "f_abc"}]}

    write_manifest(tmp_path, payload)

    assert read_manifest(tmp_path) == payload
    assert not (tmp_path / "manifest.json.tmp").exists()


def test_missing_or_broken_manifest_returns_none(tmp_path) -> None:
    assert read_manifest(tmp_path) is None

    (tmp_path / "manifest.json").write_text("{not json", encoding="utf-8")

    assert read_manifest(tmp_path) is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("My Video", "My Video"),
        ("../My: Video?", "My Video"),
        ("  .hidden.  ", "hidden"),
        ("CON", "video"),
        ("", "video"),
        ("a" * 300, "a" * 120),
    ],
)
def test_filename_stem_sanitization(name: str, expected: str) -> None:
    assert sanitize_filename_stem(name) == expected


def test_display_filename_includes_id_and_container() -> None:
    assert display_filename("A/B: C?", "dQw4w9WgXcQ", "mp4") == (
        "A B C [dQw4w9WgXcQ].mp4"
    )


def test_display_filename_is_bounded_and_safe() -> None:
    filename = display_filename("x" * 500, "dQw4w9WgXcQ", "mkv")

    assert filename.endswith(".mkv")
    assert len(filename) <= 130
    assert "/" not in filename
    assert "\\" not in filename
    assert Path(filename).name == filename
