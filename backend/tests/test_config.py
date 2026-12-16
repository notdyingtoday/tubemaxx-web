"""Tests for environment-driven configuration."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.main import create_app


def production_settings(**overrides) -> Settings:
    values = {
        "environment": "production",
        "host": "127.0.0.1",
        "trusted_proxy_ips": ["127.0.0.1", "::1"],
        "websocket_allowed_origins": ["https://testserver"],
        "enforce_single_worker": True,
        "download_rate_limit": "4M",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_defaults(monkeypatch) -> None:
    for name in (
        "TUBEMAX_HOST",
        "TUBEMAX_PORT",
        "TUBEMAX_ENVIRONMENT",
        "TUBEMAX_YTDLP_PATH",
        "TUBEMAX_DATA_DIR",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings(_env_file=None)

    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.environment == "development"
    assert settings.ytdlp_path == "yt-dlp"
    assert settings.playlist_entry_limit == 500
    assert settings.playlist_download_concurrency == 2
    assert settings.playlist_download_timeout_seconds == 6 * 3600
    assert settings.download_max_deliveries == 20
    assert settings.download_max_deliveries_per_client == 5
    assert settings.websocket_control_burst == 3
    assert settings.shutdown_timeout_seconds == 20.0
    assert settings.client_ipv6_prefix_length == 64
    assert settings.analysis_max_concurrent_per_client == 1
    assert settings.analysis_max_waiters == 16
    assert settings.analysis_global_requests == 60
    assert settings.analysis_max_requests_per_client_per_day == 500
    assert settings.download_global_requests == 30
    assert settings.download_max_stored_bytes_per_client == 16 * 1024**3
    assert settings.download_rate_limit is None
    assert settings.cors_allowed_origins == [
        "https://tubemaxx.app",
        "https://www.tubemaxx.app",
    ]
    assert isinstance(settings.data_dir, Path)


def test_environment_override(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("TUBEMAX_HOST", "127.0.0.2")
    monkeypatch.setenv("TUBEMAX_PORT", "9000")
    monkeypatch.setenv("TUBEMAX_ENVIRONMENT", "production")
    monkeypatch.setenv("TUBEMAX_YTDLP_PATH", r"C:\Tools\yt-dlp.exe")
    monkeypatch.setenv("TUBEMAX_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TUBEMAX_DOWNLOAD_RATE_LIMIT", "4M")
    monkeypatch.setenv(
        "TUBEMAX_WEBSOCKET_ALLOWED_ORIGINS",
        '["https://tube.example.test"]',
    )

    settings = Settings(_env_file=None)

    assert settings.host == "127.0.0.2"
    assert settings.port == 9000
    assert settings.environment == "production"
    assert settings.ytdlp_path == r"C:\Tools\yt-dlp.exe"
    assert settings.data_dir == tmp_path
    assert settings.websocket_allowed_origins == ["https://tube.example.test"]
    assert settings.capability_cookie_secure is True


def test_development_allows_local_overrides() -> None:
    settings = Settings(
        _env_file=None,
        environment="development",
        host="0.0.0.0",
        trusted_proxy_ips=["testclient"],
        enforce_single_worker=False,
        cookie_secure=False,
    )

    assert settings.host == "0.0.0.0"
    assert settings.trusted_proxy_ips == ["testclient"]
    assert settings.enforce_single_worker is False
    assert settings.capability_cookie_secure is False


def test_production_accepts_safe_loopback_configuration() -> None:
    settings = production_settings()

    assert settings.host == "127.0.0.1"
    assert settings.trusted_proxy_ips == ["127.0.0.1", "::1"]
    assert settings.enforce_single_worker is True
    assert settings.capability_cookie_secure is True
    assert settings.download_rate_limit == "4M"


def test_production_requires_download_rate_limit() -> None:
    with pytest.raises(ValidationError, match="DOWNLOAD_RATE_LIMIT"):
        production_settings(download_rate_limit=None)


@pytest.mark.parametrize("rate", ["0", "0M", "-1M", "unlimited", "4MB", "1.2.3M"])
def test_invalid_download_rate_limit_rejected(rate) -> None:
    with pytest.raises(ValidationError, match="download_rate_limit"):
        Settings(_env_file=None, download_rate_limit=rate)


def test_download_rate_limit_is_normalized() -> None:
    assert Settings(
        _env_file=None,
        download_rate_limit="4m",
    ).download_rate_limit == "4M"
    assert Settings(
        _env_file=None,
        download_rate_limit="500K",
    ).download_rate_limit == "500K"


def test_production_accepts_ipv6_and_cookie_secure_override() -> None:
    settings = production_settings(host="::1", cookie_secure=True)

    assert settings.host == "::1"
    assert settings.capability_cookie_secure is True


@pytest.mark.parametrize(
    "host",
    ["0.0.0.0", "::", "localhost", "example.com", "203.0.113.10", "127.0.0.1 "],
)
def test_production_rejects_unsafe_hosts(host) -> None:
    with pytest.raises(ValidationError, match="production host"):
        production_settings(host=host)


@pytest.mark.parametrize(
    "proxies",
    [
        ["0.0.0.0"],
        ["::"],
        ["203.0.113.10"],
        ["localhost"],
        ["127.0.0.0/8"],
        ["testclient"],
        [""],
    ],
)
def test_production_rejects_unsafe_trusted_proxies(proxies) -> None:
    with pytest.raises(ValidationError, match="trusted_proxy_ips"):
        production_settings(trusted_proxy_ips=proxies)


def test_production_rejects_empty_trusted_proxies() -> None:
    with pytest.raises(ValidationError, match="trusted"):
        production_settings(trusted_proxy_ips=[])


def test_production_rejects_disabled_single_worker() -> None:
    with pytest.raises(ValidationError, match="enforce_single_worker"):
        production_settings(enforce_single_worker=False)


def test_production_rejects_insecure_cookie_override() -> None:
    with pytest.raises(ValidationError, match="Secure"):
        production_settings(cookie_secure=False)


@pytest.mark.parametrize(
    ("update", "message"),
    [
        ({"host": "0.0.0.0"}, "production host"),
        ({"trusted_proxy_ips": ["0.0.0.0"]}, "trusted_proxy_ips"),
        ({"enforce_single_worker": False}, "enforce_single_worker"),
        ({"cookie_secure": False}, "Secure"),
        ({"download_rate_limit": None}, "DOWNLOAD_RATE_LIMIT"),
        ({"download_rate_limit": "bogus"}, "download_rate_limit"),
    ],
)
def test_create_app_revalidates_copied_production_settings(update, message) -> None:
    base = production_settings()
    unsafe = base.model_copy(update=update)

    with pytest.raises(ValueError, match=message):
        create_app(unsafe)


@pytest.mark.parametrize("prefix", ["0", "32", "65", "128"])
def test_invalid_ipv6_prefix_length_rejected(monkeypatch, prefix) -> None:
    monkeypatch.setenv("TUBEMAX_CLIENT_IPV6_PREFIX_LENGTH", prefix)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_analysis_client_concurrency_cannot_exceed_global() -> None:
    with pytest.raises(ValidationError, match="analysis_max_concurrent_per_client"):
        Settings(
            _env_file=None,
            analysis_max_concurrency=1,
            analysis_max_concurrent_per_client=2,
        )


def test_create_app_revalidates_copied_ipv6_prefix() -> None:
    base = Settings(_env_file=None)
    unsafe = base.model_copy(update={"client_ipv6_prefix_length": 128})

    with pytest.raises(ValueError, match="client_ipv6_prefix_length"):
        create_app(unsafe)


@pytest.mark.parametrize("port", ["0", "65536", "not-a-number"])
def test_invalid_port_rejected(monkeypatch, port) -> None:
    monkeypatch.setenv("TUBEMAX_PORT", port)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_invalid_environment_rejected(monkeypatch) -> None:
    monkeypatch.setenv("TUBEMAX_ENVIRONMENT", "staging")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "https://*.example.com",
        "https://example.com/path",
        "null",
        "ftp://example.com",
    ],
)
def test_invalid_websocket_origins_rejected(monkeypatch, origin) -> None:
    monkeypatch.setenv("TUBEMAX_WEBSOCKET_ALLOWED_ORIGINS", f'["{origin}"]')

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_production_requires_https_websocket_origins(monkeypatch) -> None:
    monkeypatch.setenv("TUBEMAX_ENVIRONMENT", "production")
    monkeypatch.setenv("TUBEMAX_DOWNLOAD_RATE_LIMIT", "4M")
    monkeypatch.setenv(
        "TUBEMAX_WEBSOCKET_ALLOWED_ORIGINS",
        '["http://tubemax.example.com"]',
    )

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_inconsistent_websocket_limits_rejected(monkeypatch) -> None:
    monkeypatch.setenv("TUBEMAX_WEBSOCKET_MAX_CONNECTIONS", "2")
    monkeypatch.setenv("TUBEMAX_WEBSOCKET_MAX_CONNECTIONS_PER_CLIENT", "3")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)

    monkeypatch.setenv("TUBEMAX_WEBSOCKET_MAX_CONNECTIONS_PER_CLIENT", "2")
    monkeypatch.setenv("TUBEMAX_WEBSOCKET_HEARTBEAT_SECONDS", "30")
    monkeypatch.setenv("TUBEMAX_WEBSOCKET_IDLE_TIMEOUT_SECONDS", "30")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_inconsistent_delivery_limits_rejected(monkeypatch) -> None:
    monkeypatch.setenv("TUBEMAX_DOWNLOAD_MAX_DELIVERIES", "2")
    monkeypatch.setenv("TUBEMAX_DOWNLOAD_MAX_DELIVERIES_PER_CLIENT", "3")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_get_settings_is_cached() -> None:
    from app.config import get_settings

    assert get_settings() is get_settings()
