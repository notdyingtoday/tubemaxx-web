"""Shared test fixtures."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.tools import ToolStatus, ToolsStatus
from tests.fakes import FakeDownloadExecutor, FakeMediaEngine


@pytest.fixture
def settings(tmp_path) -> Settings:
    """Deterministic settings that do not read the developer's .env file."""
    return Settings(
        _env_file=None,
        environment="test",
        ytdlp_path="yt-dlp",
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        data_dir=tmp_path / "data",
        websocket_allowed_origins=["http://testserver"],
    )


@pytest.fixture
def tools_available() -> ToolsStatus:
    return ToolsStatus(
        ytdlp=ToolStatus(available=True, version="2026.08.19"),
        ffmpeg=ToolStatus(available=True, version="9.0.2"),
        ffprobe=ToolStatus(available=True, version="9.0.2"),
    )


@pytest.fixture
def tools_missing() -> ToolsStatus:
    return ToolsStatus(
        ytdlp=ToolStatus(available=False, error="not_found"),
        ffmpeg=ToolStatus(available=True, version="9.0.2"),
        ffprobe=ToolStatus(available=True, version="9.0.2"),
    )


@pytest.fixture
def engine() -> FakeMediaEngine:
    return FakeMediaEngine()


@pytest.fixture
def downloader() -> FakeDownloadExecutor:
    return FakeDownloadExecutor()


@pytest.fixture
def client(
    settings, tools_available, engine, downloader
) -> Iterator[TestClient]:
    """Client with tool detection and media/download engines stubbed out."""
    app = create_app(
        settings,
        tool_detector=lambda _: tools_available,
        media_engine=engine,
        download_executor=downloader,
    )
    with TestClient(app) as test_client:
        yield test_client
