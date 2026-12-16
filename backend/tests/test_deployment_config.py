"""Offline checks for the reviewed production deployment templates."""

from __future__ import annotations

import json
from pathlib import Path

from app.config import Settings

ROOT = Path(__file__).resolve().parents[2]
NGINX = ROOT / "deploy" / "nginx" / "tubemax.conf"
SYSTEMD = ROOT / "deploy" / "systemd" / "tubemax.service"
DEPLOY_ENV = ROOT / "deploy" / "tubemax.env.example"
BACKEND_ENV = ROOT / "backend" / ".env.example"


def test_nginx_overwrites_client_identity_and_matches_body_limit() -> None:
    text = NGINX.read_text(encoding="utf-8")

    assert text.count("{") == text.count("}")
    assert "client_max_body_size 64k;" in text
    assert Settings(_env_file=None).max_request_body_bytes == 65536
    assert "proxy_set_header X-Real-IP $remote_addr;" in text
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in text
    directives = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    assert "$proxy_add_x_forwarded_for" not in directives
    assert "return 301 https://tubemax.example.com$request_uri;" in text
    assert "Strict-Transport-Security" in text
    assert 'Strict-Transport-Security "max-age=31536000"' in text
    assert "includeSubDomains" not in text
    assert "Content-Security-Policy" in text
    assert "ssl_protocols       TLSv1.2 TLSv1.3;" in text
    assert "listen 80 default_server;" in text
    assert "listen 443 ssl default_server;" in text
    assert "ssl_reject_handshake on;" in text
    assert "Nginx 1.24.x" in text
    assert "limit_req_zone $binary_remote_addr" in text
    assert "limit_conn_zone $binary_remote_addr" in text
    assert "limit_rate 8m;" in text


def test_nginx_proxies_api_and_websockets_with_bounded_timeouts() -> None:
    text = NGINX.read_text(encoding="utf-8")

    assert "location /api/ws/ {" in text
    ws_start = text.index("location /api/ws/ {")
    ws_block = text[ws_start : text.index("    }", ws_start)]
    assert "proxy_set_header X-Real-IP $remote_addr;" in ws_block
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in ws_block
    assert "proxy_set_header Upgrade $http_upgrade;" in ws_block
    assert "proxy_set_header Connection $connection_upgrade;" in ws_block
    assert "limit_req zone=tubemax_general burst=20 nodelay;" in ws_block
    assert "proxy_read_timeout 3600s;" in ws_block
    assert "location = /api/downloads {" in text
    assert "location /api/analyze {" in text
    assert "location ~ ^/api/downloads/[^/]+/files/[^/]+$ {" in text
    assert "location ~ ^/api/downloads/[^/]+/archive$ {" in text
    assert "proxy_pass http://tubemax_backend;" in text
    assert "proxy_buffering off;" in text
    assert "try_files $uri $uri/ /index.html;" in text


def test_systemd_runs_one_worker_on_loopback_without_proxy_header_trust() -> None:
    text = SYSTEMD.read_text(encoding="utf-8")

    assert "User=tubemax" in text
    assert "Group=tubemax" in text
    assert "--host 127.0.0.1" in text
    assert "--workers 1" in text
    assert "--no-proxy-headers" in text
    assert "--proxy-headers" not in text
    assert "Environment=HOME=/var/lib/tubemax" in text
    assert "StateDirectory=tubemax" in text
    assert "StateDirectoryMode=0700" in text
    assert "ReadWritePaths=/var/lib/tubemax" in text
    assert "UMask=0077" in text
    assert "ProtectSystem=strict" in text
    assert "NoNewPrivileges=true" in text
    assert "CapabilityBoundingSet=" in text
    assert "CPUQuota=150%" in text
    assert "MemoryHigh=2G" in text
    assert "MemoryMax=3G" in text
    assert "MemorySwapMax=0" in text
    assert "TasksMax=256" in text
    assert "LimitNOFILE=8192" in text
    assert "--ws-max-size 65536" in text
    assert "--ws-ping-interval 30" in text
    assert "ReadWritePaths=/var/lib/tubemax" in text


def test_nginx_adds_global_backstops_without_removing_per_ip_controls() -> None:
    text = NGINX.read_text(encoding="utf-8")
    directives = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )

    assert "limit_req_zone $binary_remote_addr zone=tubemax_analyze" in text
    assert "limit_req_zone $binary_remote_addr zone=tubemax_download" in text
    assert "limit_conn_zone $binary_remote_addr zone=tubemax_conn" in text
    assert "limit_req_zone $server_name zone=tubemax_global:" in text
    assert "limit_req_zone $server_name zone=tubemax_global_analyze:" in text
    assert "limit_req_zone $server_name zone=tubemax_global_download:" in text
    assert "limit_conn_zone $server_name zone=tubemax_global_conn:" in text
    assert "limit_conn tubemax_global_conn 120;" in text
    assert "limit_req zone=tubemax_global_analyze burst=20 nodelay;" in text
    assert "limit_req zone=tubemax_global_download burst=10 nodelay;" in text
    assert "limit_req zone=tubemax_global burst=40 nodelay;" in text
    assert "$proxy_add_x_forwarded_for" not in directives


def test_production_environment_file_parses_and_contains_resource_controls() -> None:
    settings = Settings(_env_file=DEPLOY_ENV)  # type: ignore[call-arg]
    assert settings.environment == "production"
    assert settings.host == "127.0.0.1"
    assert settings.trusted_proxy_ips == ["127.0.0.1", "::1"]
    assert settings.max_request_body_bytes == 65536
    assert settings.enforce_single_worker is True
    assert settings.capability_cookie_secure is True
    assert settings.client_ipv6_prefix_length == 64
    assert settings.analysis_max_concurrent_per_client == 1
    assert settings.analysis_max_waiters == 16
    assert settings.analysis_global_requests == 60
    assert settings.download_global_requests == 30
    assert settings.download_max_stored_bytes_per_client == 16 * 1024**3
    assert settings.download_rate_limit == "4M"
    assert settings.download_storage_watch_interval_seconds == 0.25
    assert settings.download_max_deliveries == 20
    assert settings.download_max_deliveries_per_client == 5
    assert settings.websocket_control_burst == 3
    assert settings.shutdown_timeout_seconds == 20.0
    assert settings.cors_allowed_origins == [
        "https://tubemaxx.app",
        "https://www.tubemaxx.app",
    ]
    assert settings.websocket_allowed_origins == [
        "https://tubemaxx.app",
        "https://www.tubemaxx.app",
    ]

    keys = {
        line.split("=", 1)[0].strip()
        for line in DEPLOY_ENV.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#") and "=" in line
    }
    required = {
        "TUBEMAX_TRUSTED_PROXY_IPS",
        "TUBEMAX_MAX_REQUEST_BODY_BYTES",
        "TUBEMAX_CLIENT_RATE_WINDOW_SECONDS",
        "TUBEMAX_CLIENT_ANALYSIS_REQUESTS",
        "TUBEMAX_CLIENT_DOWNLOAD_REQUESTS",
        "TUBEMAX_CLIENT_IPV6_PREFIX_LENGTH",
        "TUBEMAX_RETRY_AFTER_SECONDS",
        "TUBEMAX_CORS_ALLOWED_ORIGINS",
        "TUBEMAX_WEBSOCKET_ALLOWED_ORIGINS",
        "TUBEMAX_WEBSOCKET_MAX_CONNECTIONS",
        "TUBEMAX_WEBSOCKET_MAX_CONNECTIONS_PER_CLIENT",
        "TUBEMAX_WEBSOCKET_MAX_CONNECTIONS_PER_JOB",
        "TUBEMAX_WEBSOCKET_HEARTBEAT_SECONDS",
        "TUBEMAX_WEBSOCKET_IDLE_TIMEOUT_SECONDS",
        "TUBEMAX_WEBSOCKET_MAX_MESSAGE_BYTES",
        "TUBEMAX_WEBSOCKET_SEND_TIMEOUT_SECONDS",
        "TUBEMAX_WEBSOCKET_CONTROL_BURST",
        "TUBEMAX_ANALYSIS_MAX_CONCURRENCY",
        "TUBEMAX_ANALYSIS_MAX_CONCURRENT_PER_CLIENT",
        "TUBEMAX_ANALYSIS_MAX_WAITERS",
        "TUBEMAX_ANALYSIS_GLOBAL_REQUESTS",
        "TUBEMAX_ANALYSIS_MAX_REQUESTS_PER_CLIENT_PER_DAY",
        "TUBEMAX_ANALYSIS_QUEUE_TIMEOUT_SECONDS",
        "TUBEMAX_DOWNLOAD_MAX_ACTIVE_JOBS_PER_CLIENT",
        "TUBEMAX_DOWNLOAD_GLOBAL_REQUESTS",
        "TUBEMAX_DOWNLOAD_RATE_LIMIT",
        "TUBEMAX_DOWNLOAD_MAX_DELIVERIES",
        "TUBEMAX_DOWNLOAD_MAX_DELIVERIES_PER_CLIENT",
        "TUBEMAX_DOWNLOAD_MAX_JOBS_PER_CLIENT_PER_DAY",
        "TUBEMAX_SHUTDOWN_TIMEOUT_SECONDS",
        "TUBEMAX_DOWNLOAD_MAX_RETAINED_JOBS",
        "TUBEMAX_DOWNLOAD_QUEUE_TIMEOUT_SECONDS",
        "TUBEMAX_DOWNLOAD_MAX_PLAYLIST_ITEMS",
        "TUBEMAX_DOWNLOAD_MAX_JOB_BYTES",
        "TUBEMAX_DOWNLOAD_MAX_TOTAL_BYTES",
        "TUBEMAX_DOWNLOAD_MAX_STORED_BYTES_PER_CLIENT",
        "TUBEMAX_FFMPEG_APPROVED_VERSIONS",
        "TUBEMAX_FFPROBE_APPROVED_VERSIONS",
        "TUBEMAX_DOWNLOAD_STORAGE_WATCH_INTERVAL_SECONDS",
        "TUBEMAX_DOWNLOAD_MIN_FREE_BYTES",
        "TUBEMAX_ARCHIVE_MAX_CONCURRENT",
        "TUBEMAX_ARCHIVE_WAIT_TIMEOUT_SECONDS",
        "TUBEMAX_ENFORCE_SINGLE_WORKER",
    }
    assert required <= keys
    template = DEPLOY_ENV.read_text(encoding="utf-8")
    assert "TUBEMAX_FFMPEG_APPROVED_VERSIONS=" in template
    assert "TUBEMAX_FFPROBE_APPROVED_VERSIONS=" in template
    assert "No versions" in template and "explicitly list" in template
    assert settings.ffmpeg_approved_versions == []
    assert settings.ffprobe_approved_versions == []


def test_environment_examples_do_not_contain_obvious_secrets() -> None:
    for path in (DEPLOY_ENV, BACKEND_ENV):
        text = path.read_text(encoding="utf-8").lower()
        for forbidden in ("password=", "secret=", "api_key=", "private_key=", "token="):
            assert forbidden not in text, f"{forbidden} found in {path}"

    deploy_line = next(
        line
        for line in DEPLOY_ENV.read_text(encoding="utf-8").splitlines()
        if line.startswith("TUBEMAX_TRUSTED_PROXY_IPS=")
    )
    value = deploy_line.split("=", 1)[1].strip().strip("'\"")
    assert json.loads(value) == ["127.0.0.1", "::1"]
