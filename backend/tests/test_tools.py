"""Tests for external tool detection."""

import subprocess
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.tools import (
    MediaToolVerificationError,
    ToolStatus,
    ToolsStatus,
    _parse_version,
    detect_tools,
    resolve_tool_executable,
    validate_production_tools,
)


def make_settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def production_settings(**overrides) -> Settings:
    values = {
        "environment": "production",
        "host": "127.0.0.1",
        "trusted_proxy_ips": ["127.0.0.1"],
        "websocket_allowed_origins": ["https://testserver"],
        "download_rate_limit": "4M",
        "ffmpeg_approved_versions": ["9.0.2"],
        "ffprobe_approved_versions": ["9.0.2"],
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def tools_status(
    *,
    ffmpeg: ToolStatus | None = None,
    ffprobe: ToolStatus | None = None,
) -> ToolsStatus:
    return ToolsStatus(
        ytdlp=ToolStatus(available=True, version="2026.08.19"),
        ffmpeg=(
            ffmpeg
            if ffmpeg is not None
            else ToolStatus(available=True, version="9.0.2")
        ),
        ffprobe=(
            ffprobe
            if ffprobe is not None
            else ToolStatus(available=True, version="9.0.2")
        ),
    )


def completed(stdout: str = "", stderr: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(
        args=["tool", "--version"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def test_parse_ytdlp_version() -> None:
    assert _parse_version("yt-dlp", "2026.08.19\n") == "2026.08.19"


def test_parse_ffmpeg_version() -> None:
    output = (
        "ffmpeg version 9.0.2-essentials_build-www.gyan.dev Copyright (c) 2000-2026\n"
        "built with gcc 15.2.0\n"
    )
    assert _parse_version("ffmpeg", output) == "9.0.2-essentials_build-www.gyan.dev"


def test_parse_ffprobe_version_from_stderr() -> None:
    assert _parse_version("ffprobe", "ffprobe version 7.1 Copyright (c) 2007-2024") == "7.1"


def test_parse_version_rejects_empty_output() -> None:
    assert _parse_version("yt-dlp", "   ") is None


def test_parse_ffmpeg_rejects_unrelated_output() -> None:
    assert _parse_version("ffmpeg", "not a version banner") is None


def test_parse_version_is_truncated() -> None:
    assert len(_parse_version("yt-dlp", "x" * 500)) == 100


def test_detect_tools_all_available() -> None:
    outputs = {
        "yt-dlp": completed(stdout="2026.08.19\n"),
        "ffmpeg": completed(stdout="ffmpeg version 9.0.2 Copyright\n"),
        "ffprobe": completed(stdout="ffprobe version 9.0.2 Copyright\n"),
    }

    def fake_run(args, **kwargs):
        return outputs[args[0].rsplit("/", 1)[-1]]

    with (
        patch("app.services.tools.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"),
        patch("app.services.tools.subprocess.run", side_effect=fake_run) as run,
    ):
        status = detect_tools(make_settings())

    assert status.ytdlp.available and status.ytdlp.version == "2026.08.19"
    assert status.ffmpeg.available and status.ffmpeg.version == "9.0.2"
    assert status.ffprobe.available and status.ffprobe.version == "9.0.2"
    assert status.ready is True
    assert run.call_count == 3


def test_detect_tools_missing_binary(tmp_path) -> None:
    # Point sys.executable and sys.prefix at an empty dir so the venv-bin
    # lookup also misses.
    fake_python = tmp_path / "bin" / "python"
    fake_python.parent.mkdir(parents=True)
    fake_python.write_text("")
    with (
        patch("app.services.tools.sys.executable", str(fake_python)),
        patch("app.services.tools.sys.prefix", str(tmp_path)),
        patch("app.services.tools.shutil.which", return_value=None),
    ):
        status = detect_tools(make_settings())

    assert status.ytdlp == ToolStatus(available=False, error="not_found")
    assert status.ready is False


def test_resolve_finds_tool_next_to_python_without_path(tmp_path) -> None:
    """yt-dlp in the venv bin dir is found even when PATH does not have it.

    This is the exact failure Faisal hit: ``.venv/bin/python -m uvicorn``
    without activating the venv leaves ``.venv/bin`` off PATH, so plain
    ``shutil.which("yt-dlp")`` returned nothing and health went degraded.
    """
    venv_bin = tmp_path / "bin"
    venv_bin.mkdir()
    tool = venv_bin / "yt-dlp"
    tool.write_text("#!/bin/sh\necho 2026.08.19\n")
    tool.chmod(0o755)
    fake_python = venv_bin / "python"
    fake_python.write_text("")
    with (
        patch("app.services.tools.sys.executable", str(fake_python)),
        patch("app.services.tools.shutil.which", return_value=None),
    ):
        assert resolve_tool_executable("yt-dlp") == str(tool)


def test_detect_tools_non_zero_exit() -> None:
    with (
        patch("app.services.tools.shutil.which", return_value="/usr/bin/yt-dlp"),
        patch("app.services.tools.subprocess.run", return_value=completed(returncode=1)),
    ):
        status = detect_tools(make_settings())

    assert status.ytdlp.available is False
    assert status.ytdlp.error == "execution_failed"
    assert status.ytdlp.version is None


def test_detect_tools_timeout() -> None:
    with (
        patch("app.services.tools.shutil.which", return_value="/usr/bin/yt-dlp"),
        patch(
            "app.services.tools.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="yt-dlp", timeout=5),
        ),
    ):
        status = detect_tools(make_settings())

    assert status.ytdlp.available is False
    assert status.ytdlp.error == "timeout"


def test_detect_tools_unexpected_output() -> None:
    with (
        patch("app.services.tools.shutil.which", return_value="/usr/bin/yt-dlp"),
        patch("app.services.tools.subprocess.run", return_value=completed(stdout="")),
    ):
        status = detect_tools(make_settings())

    assert status.ytdlp.available is False
    assert status.ytdlp.error == "unrecognized_output"


def test_detect_tools_permission_error() -> None:
    with (
        patch("app.services.tools.shutil.which", return_value="/usr/bin/yt-dlp"),
        patch("app.services.tools.subprocess.run", side_effect=PermissionError),
    ):
        status = detect_tools(make_settings())

    assert status.ytdlp.available is False
    assert status.ytdlp.error == "permission_denied"


def test_detect_tools_ready_requires_ytdlp_and_ffmpeg() -> None:
    with (
        patch("app.services.tools.shutil.which", side_effect=lambda name: None if name == "ffmpeg" else f"/usr/bin/{name}"),
        patch(
            "app.services.tools.subprocess.run",
            side_effect=lambda args, **kwargs: completed(stdout="2026.08.19\n"),
        ),
    ):
        status = detect_tools(make_settings())

    assert status.ytdlp.available is True
    assert status.ffmpeg.available is False
    assert status.ready is False


def test_probe_uses_tool_specific_version_flag() -> None:
    """FFmpeg and FFprobe reject ``--version``; yt-dlp rejects ``-version``."""
    with (
        patch("app.services.tools.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"),
        patch(
            "app.services.tools.subprocess.run",
            return_value=completed(stdout="1.0\n"),
        ) as run,
    ):
        detect_tools(make_settings())

    flags = {call.args[0][0].rsplit("/", 1)[-1]: call.args[0][1] for call in run.call_args_list}
    assert flags == {"yt-dlp": "--version", "ffmpeg": "-version", "ffprobe": "-version"}


def test_detect_tools_uses_configured_path() -> None:
    with (
        patch("app.services.tools.shutil.which", return_value="/custom/yt-dlp") as which,
        patch("app.services.tools.subprocess.run", return_value=completed(stdout="1.0\n")),
    ):
        detect_tools(make_settings(ytdlp_path=r"C:\Custom\yt-dlp.exe"))

    which.assert_any_call(r"C:\Custom\yt-dlp.exe")


def test_development_tool_validation_allows_missing_tools() -> None:
    validate_production_tools(
        make_settings(environment="development"),
        tools_status(
            ffmpeg=ToolStatus(available=False, error="not_found"),
            ffprobe=ToolStatus(available=False, error="not_found"),
        ),
    )


def test_production_tool_validation_rejects_missing_approvals() -> None:
    with pytest.raises(MediaToolVerificationError, match="FFMPEG_APPROVED_VERSIONS"):
        validate_production_tools(
            production_settings(
                ffmpeg_approved_versions=[],
                ffprobe_approved_versions=[],
            ),
            tools_status(),
        )


def test_production_tool_validation_rejects_missing_ffmpeg() -> None:
    with pytest.raises(MediaToolVerificationError, match="ffmpeg"):
        validate_production_tools(
            production_settings(),
            tools_status(ffmpeg=ToolStatus(available=False, error="not_found")),
        )


def test_production_tool_validation_rejects_unapproved_ffmpeg() -> None:
    with pytest.raises(MediaToolVerificationError, match="not approved"):
        validate_production_tools(
            production_settings(ffmpeg_approved_versions=["9.0.1"]),
            tools_status(ffmpeg=ToolStatus(available=True, version="9.0.2")),
        )


def test_production_tool_validation_rejects_missing_ffprobe() -> None:
    with pytest.raises(MediaToolVerificationError, match="ffprobe"):
        validate_production_tools(
            production_settings(),
            tools_status(ffprobe=ToolStatus(available=False, error="not_found")),
        )


def test_production_tool_validation_rejects_missing_ffprobe_approval() -> None:
    with pytest.raises(
        MediaToolVerificationError,
        match="FFPROBE_APPROVED_VERSIONS",
    ):
        validate_production_tools(
            production_settings(ffprobe_approved_versions=[]),
            tools_status(),
        )


def test_production_tool_validation_rejects_unapproved_ffprobe() -> None:
    with pytest.raises(MediaToolVerificationError, match="not approved"):
        validate_production_tools(
            production_settings(ffprobe_approved_versions=["9.0.1"]),
            tools_status(ffprobe=ToolStatus(available=True, version="9.0.2")),
        )


def test_production_tool_validation_accepts_explicit_approvals() -> None:
    validate_production_tools(production_settings(), tools_status())


def test_create_app_rejects_unverified_tools_in_production(tmp_path) -> None:
    settings = production_settings(
        data_dir=tmp_path / "data",
        ffmpeg_approved_versions=["9.0.1"],
    )
    app = create_app(settings, tool_detector=lambda _: tools_status())

    with pytest.raises(MediaToolVerificationError):
        with TestClient(app):
            pass


def test_create_app_accepts_approved_tools_in_production(tmp_path) -> None:
    settings = production_settings(data_dir=tmp_path / "data")
    app = create_app(settings, tool_detector=lambda _: tools_status())

    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/api/health").status_code == 200
