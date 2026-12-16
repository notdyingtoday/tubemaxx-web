"""Regression tests for the P0 workload, body, storage, and proxy controls."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import threading
import time
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.api.downloads as downloads_api
import app.services.downloads as downloads_module
from app.core.client import SlidingWindowLimiter, resolve_client_ip
from app.core.errors import AppError
from app.core.http import RequestBodyLimitMiddleware
from app.main import create_app
from app.services.download_executor import ExecutedDownload
from app.services.download_storage import (
    DOWNLOADS_ROOT_MARKER_NAME,
    downloads_root_is_managed,
    write_downloads_root_marker,
)
from app.services.single_instance import SingleInstanceLock
from tests.factories import playlist_info, video_info

VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
PLAYLIST_URL = "https://www.youtube.com/playlist?list=PLexample1234567890"
DISK = namedtuple("DiskUsage", "total used free")


def post_analyze(client: TestClient, url: str = VIDEO_URL, **headers):
    return client.post(
        "/api/analyze",
        json={"url": url, "mode": "video"},
        headers=headers,
    )


def create_download(client: TestClient, **overrides):
    payload = {"url": VIDEO_URL, "container": "mp4"}
    payload.update(overrides)
    return client.post("/api/downloads", json=payload)


def wait_for(client: TestClient, job_id: str, statuses: set[str], timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    latest = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/downloads/{job_id}")
        assert response.status_code == 200
        latest = response.json()
        if latest["status"] in statuses:
            return latest
        time.sleep(0.01)
    raise AssertionError(f"Job did not reach {statuses}; latest={latest}")


def configure_one_item_playlist(engine) -> None:
    engine.playlist_result = playlist_info(
        entries=[
            {
                "id": "vid00000001",
                "title": "Item 1",
                "url": "https://www.youtube.com/watch?v=vid00000001",
            }
        ],
        playlist_count=1,
    )
    engine.video_results["https://www.youtube.com/watch?v=vid00000001"] = video_info(
        id="vid00000001",
        title="Item 1",
        webpage_url="https://www.youtube.com/watch?v=vid00000001",
    )


def configure_small_playlist_item(engine) -> None:
    configure_one_item_playlist(engine)
    engine.video_results["https://www.youtube.com/watch?v=vid00000001"] = video_info(
        id="vid00000001",
        title="Item 1",
        webpage_url="https://www.youtube.com/watch?v=vid00000001",
        formats=[
            {
                "format_id": "22",
                "ext": "mp4",
                "vcodec": "avc1.64001F",
                "acodec": "mp4a.40.2",
                "width": 1280,
                "height": 720,
                "fps": 30,
                "filesize": 10,
                "protocol": "https",
            }
        ],
    )


def tiny_video_info():
    return video_info(
        formats=[
            {
                "format_id": "22",
                "ext": "mp4",
                "vcodec": "avc1.64001F",
                "acodec": "mp4a.40.2",
                "width": 1280,
                "height": 720,
                "fps": 30,
                "filesize": 10,
                "protocol": "https",
            }
        ],
    )


class GrowingExecutor:
    """Writes an oversized partial file and waits for the watchdog."""

    async def execute(
        self,
        *,
        plan,
        workspace: Path,
        url: str,
        title: str,
        duration_seconds: int | None,
        on_progress,
    ) -> ExecutedDownload:
        workspace.mkdir(parents=True, exist_ok=True)
        partial = workspace / "growing.part"
        partial.write_bytes(b"x" * 200)
        await asyncio.sleep(30)
        return ExecutedDownload(
            path=partial,
            width=1280,
            height=720,
            fps=30,
            video_codec="h264",
            audio_codec="aac",
            duration_seconds=duration_seconds,
            transcoded=False,
        )


@contextmanager
def custom_client(settings, engine, downloader, tools_available, **updates):
    local_settings = settings.model_copy(update=updates)
    app = create_app(
        local_settings,
        tool_detector=lambda _: tools_available,
        media_engine=engine,
        download_executor=downloader,
    )
    with TestClient(app) as local_client:
        yield local_client


def make_directory_link(link: Path, target: Path) -> None:
    """Create a directory symlink, or a Windows junction when symlinks fail."""
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if completed.returncode == 0:
            return
    pytest.skip("directory symlinks/junctions are not supported here")


def test_analysis_concurrency_rejects_excess_work(client, settings, engine, downloader, tools_available):
    engine.default_video = video_info()
    engine.wait_video = True

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        analysis_max_concurrency=1,
        analysis_queue_timeout_seconds=0.05,
    ) as local_client:
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(post_analyze, local_client)
            assert engine.video_entered.wait(timeout=3)

            second = post_analyze(local_client)

            assert second.status_code == 429
            assert second.json()["error"]["code"] == "analysis_busy"
            assert second.headers["retry-after"] == "5"

            engine.video_release.set()
            assert first.result(timeout=3).status_code == 200


def test_analysis_per_client_rate_limit_and_retry_after(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        client_analysis_requests=2,
        client_rate_window_seconds=60,
    ) as local_client:
        assert post_analyze(local_client).status_code == 200
        assert post_analyze(local_client).status_code == 200

        rejected = post_analyze(local_client)

        assert rejected.status_code == 429
        assert rejected.json()["error"]["code"] == "rate_limited"
        assert int(rejected.headers["retry-after"]) >= 1


def test_analysis_per_client_concurrency_limit(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()
    engine.wait_video = True

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        analysis_max_concurrency=2,
        analysis_max_concurrent_per_client=1,
        analysis_max_waiters=4,
    ) as local_client:
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(
                post_analyze,
                local_client,
                VIDEO_URL,
                **{"X-Real-IP": "203.0.113.10"},
            )
            assert engine.video_entered.wait(timeout=3)

            second = post_analyze(
                local_client,
                **{"X-Real-IP": "203.0.113.10"},
            )

            assert second.status_code == 429
            assert second.json()["error"]["code"] == "analysis_busy"
            assert int(second.headers["retry-after"]) >= 1

            engine.video_release.set()
            assert first.result(timeout=3).status_code == 200
            assert len(engine.calls) == 1


def test_analysis_waiter_limit_rejects_excess_work(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()
    engine.wait_video = True

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        analysis_max_concurrency=1,
        analysis_max_concurrent_per_client=1,
        analysis_max_waiters=1,
        analysis_queue_timeout_seconds=2,
    ) as local_client:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(
                post_analyze,
                local_client,
                VIDEO_URL,
                **{"X-Real-IP": "203.0.113.20"},
            )
            assert engine.video_entered.wait(timeout=3)
            second = pool.submit(
                post_analyze,
                local_client,
                VIDEO_URL,
                **{"X-Real-IP": "203.0.113.21"},
            )
            gate = local_client.app.state.analysis_gate
            deadline = time.monotonic() + 3
            while gate._waiters < 1 and time.monotonic() < deadline:
                time.sleep(0.01)

            try:
                third = post_analyze(
                    local_client,
                    **{"X-Real-IP": "203.0.113.22"},
                )
                assert third.status_code == 429
                assert third.json()["error"]["code"] == "analysis_busy"
            finally:
                engine.video_release.set()

            assert first.result(timeout=3).status_code == 200
            assert second.result(timeout=3).status_code == 200


def test_analysis_global_rate_limit_across_client_keys(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        client_analysis_requests=10,
        analysis_global_requests=1,
    ) as local_client:
        assert post_analyze(
            local_client,
            **{"X-Real-IP": "203.0.113.30"},
        ).status_code == 200

        rejected = post_analyze(
            local_client,
            **{"X-Real-IP": "203.0.113.31"},
        )

        assert rejected.status_code == 429
        assert rejected.json()["error"]["code"] == "rate_limited"


def test_analysis_per_client_daily_quota(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        client_analysis_requests=10,
        analysis_global_requests=10,
        analysis_max_requests_per_client_per_day=1,
    ) as local_client:
        assert post_analyze(
            local_client,
            **{"X-Real-IP": "203.0.113.40"},
        ).status_code == 200

        rejected = post_analyze(
            local_client,
            **{"X-Real-IP": "203.0.113.40"},
        )
        assert rejected.status_code == 429
        assert rejected.json()["error"]["code"] == "rate_limited"

        assert post_analyze(
            local_client,
            **{"X-Real-IP": "203.0.113.41"},
        ).status_code == 200


def test_ipv6_64_shares_analysis_limits(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        client_analysis_requests=1,
        analysis_global_requests=10,
    ) as local_client:
        assert post_analyze(
            local_client,
            **{"X-Real-IP": "2001:db8:1:2::1"},
        ).status_code == 200

        rejected = post_analyze(
            local_client,
            **{"X-Real-IP": "2001:db8:1:2::2"},
        )
        assert rejected.status_code == 429
        assert rejected.json()["error"]["code"] == "rate_limited"

        assert post_analyze(
            local_client,
            **{"X-Real-IP": "2001:db8:1:3::1"},
        ).status_code == 200


def test_analysis_rejection_logging_omits_client_and_url(
    client, settings, engine, downloader, tools_available, caplog
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        client_analysis_requests=1,
        analysis_global_requests=10,
    ) as local_client:
        assert post_analyze(
            local_client,
            **{"X-Real-IP": "203.0.113.50"},
        ).status_code == 200

        with caplog.at_level(logging.INFO, logger="app.core.client"):
            assert post_analyze(
                local_client,
                **{"X-Real-IP": "203.0.113.50"},
            ).status_code == 429
            assert post_analyze(
                local_client,
                **{"X-Real-IP": "203.0.113.50"},
            ).status_code == 429

    messages = [
        record.getMessage()
        for record in caplog.records
        if "abuse_limit_rejected" in record.getMessage()
    ]
    assert len(messages) == 1
    assert "scope=analysis" in messages[0]
    assert "reason=client_rate" in messages[0]
    assert "203.0.113.50" not in messages[0]
    assert VIDEO_URL not in messages[0]


def test_trusted_proxy_headers_are_used_for_the_client_key(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        client_analysis_requests=1,
        client_rate_window_seconds=60,
    ) as local_client:
        assert post_analyze(local_client, **{"X-Real-IP": "198.51.100.1"}).status_code == 200
        assert post_analyze(local_client, **{"X-Real-IP": "198.51.100.1"}).status_code == 429
        assert post_analyze(local_client, **{"X-Real-IP": "198.51.100.2"}).status_code == 200


def test_per_client_active_download_limit(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()
    downloader.wait_after_progress = True

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        download_concurrency=2,
        download_max_active_jobs=4,
        download_max_active_jobs_per_client=1,
    ) as local_client:
        first = local_client.post(
            "/api/downloads",
            json={"url": VIDEO_URL, "container": "mp4"},
            headers={"X-Real-IP": "198.51.100.1"},
        )
        assert first.status_code == 202
        assert downloader.entered.wait(timeout=3)

        same_client = local_client.post(
            "/api/downloads",
            json={"url": VIDEO_URL, "container": "mp4"},
            headers={"X-Real-IP": "198.51.100.1"},
        )
        other_client = local_client.post(
            "/api/downloads",
            json={"url": VIDEO_URL, "container": "mp4"},
            headers={"X-Real-IP": "198.51.100.2"},
        )

        assert same_client.status_code == 429
        assert same_client.json()["error"]["code"] == "client_job_limit"
        assert int(same_client.headers["retry-after"]) >= 1
        assert other_client.status_code == 202

        local_client.delete(f"/api/downloads/{first.json()['job_id']}")
        local_client.delete(f"/api/downloads/{other_client.json()['job_id']}")
        downloader.release.set()


def test_per_client_daily_download_quota(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_jobs_per_client_per_day=1,
    ) as local_client:
        first = create_download(local_client)
        wait_for(local_client, first.json()["job_id"], {"completed"})

        second = create_download(local_client)

        assert second.status_code == 429
        assert second.json()["error"]["code"] == "client_daily_quota"
        assert int(second.headers["retry-after"]) >= 1


def _assert_job_preserved(manager, job, *, status: str) -> None:
    assert manager._jobs.get(job.job_id) is job
    assert job.status == status
    assert job.workspace is not None


def test_download_global_admission_limit_across_client_keys(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        client_download_requests=10,
        download_global_requests=1,
        download_max_active_jobs=10,
        download_max_active_jobs_per_client=10,
    ) as local_client:
        first = local_client.post(
            "/api/downloads",
            json={"url": VIDEO_URL, "container": "mp4"},
            headers={"X-Real-IP": "203.0.113.60"},
        )
        assert first.status_code == 202

        second = local_client.post(
            "/api/downloads",
            json={"url": VIDEO_URL, "container": "mp4"},
            headers={"X-Real-IP": "203.0.113.61"},
        )

        assert second.status_code == 429
        assert second.json()["error"]["code"] == "rate_limited"
        manager = local_client.app.state.downloads
        assert len(manager._jobs) == 1


def test_download_rejection_logging_omits_client_and_url(
    client, settings, engine, downloader, tools_available, caplog
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        client_download_requests=10,
        download_global_requests=1,
        download_max_active_jobs=10,
        download_max_active_jobs_per_client=10,
    ) as local_client:
        first = local_client.post(
            "/api/downloads",
            json={"url": VIDEO_URL, "container": "mp4"},
            headers={"X-Real-IP": "203.0.113.62"},
        )
        assert first.status_code == 202

        with caplog.at_level(logging.INFO, logger="app.services.downloads"):
            assert local_client.post(
                "/api/downloads",
                json={"url": VIDEO_URL, "container": "mp4"},
                headers={"X-Real-IP": "203.0.113.63"},
            ).status_code == 429
            assert local_client.post(
                "/api/downloads",
                json={"url": VIDEO_URL, "container": "mp4"},
                headers={"X-Real-IP": "203.0.113.63"},
            ).status_code == 429

    messages = [
        record.getMessage()
        for record in caplog.records
        if "abuse_limit_rejected" in record.getMessage()
    ]
    assert len(messages) == 1
    assert "scope=download" in messages[0]
    assert "reason=global_rate" in messages[0]
    assert "203.0.113.63" not in messages[0]
    assert VIDEO_URL not in messages[0]


def test_download_per_prefix_storage_budget_rejects_before_job(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = tiny_video_info()
    downloader.content = b"1234567890"

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        client_download_requests=10,
        download_global_requests=10,
        download_max_stored_bytes_per_client=10,
        download_max_active_jobs=10,
        download_max_active_jobs_per_client=10,
    ) as local_client:
        first = local_client.post(
            "/api/downloads",
            json={"url": VIDEO_URL, "container": "mp4"},
            headers={"X-Real-IP": "2001:db8:1:2::1"},
        )
        assert first.status_code == 202
        wait_for(local_client, first.json()["job_id"], {"completed"})

        second = local_client.post(
            "/api/downloads",
            json={"url": VIDEO_URL, "container": "mp4"},
            headers={"X-Real-IP": "2001:db8:1:2::2"},
        )

        assert second.status_code == 507
        assert second.json()["error"]["code"] == "storage_quota_exceeded"
        manager = local_client.app.state.downloads
        assert len(manager._jobs) == 1


def test_ipv6_64_shares_download_daily_quota(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        trusted_proxy_ips=["testclient"],
        client_download_requests=10,
        download_global_requests=10,
        download_max_jobs_per_client_per_day=1,
        download_max_active_jobs=10,
        download_max_active_jobs_per_client=10,
    ) as local_client:
        first = local_client.post(
            "/api/downloads",
            json={"url": VIDEO_URL, "container": "mp4"},
            headers={"X-Real-IP": "2001:db8:1:4::1"},
        )
        assert first.status_code == 202

        second = local_client.post(
            "/api/downloads",
            json={"url": VIDEO_URL, "container": "mp4"},
            headers={"X-Real-IP": "2001:db8:1:4::2"},
        )
        assert second.status_code == 429
        assert second.json()["error"]["code"] == "client_daily_quota"

        third = local_client.post(
            "/api/downloads",
            json={"url": VIDEO_URL, "container": "mp4"},
            headers={"X-Real-IP": "2001:db8:1:5::1"},
        )
        assert third.status_code == 202


def test_daily_quota_rejection_preserves_retained_job(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_retained_jobs=1,
        download_max_jobs_per_client_per_day=1,
    ) as local_client:
        first = create_download(local_client)
        first_id = first.json()["job_id"]
        wait_for(local_client, first_id, {"completed"})
        manager = local_client.app.state.downloads
        first_job = manager._jobs[first_id]

        rejected = create_download(local_client)

        assert rejected.status_code == 429
        assert rejected.json()["error"]["code"] == "client_daily_quota"
        _assert_job_preserved(manager, first_job, status="completed")
        assert local_client.get(f"/api/downloads/{first_id}").status_code == 200


def test_rejected_creation_does_not_clean_an_expired_job(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_retained_jobs=1,
        download_max_jobs_per_client_per_day=1,
    ) as local_client:
        first = create_download(local_client)
        first_id = first.json()["job_id"]
        wait_for(local_client, first_id, {"completed"})
        manager = local_client.app.state.downloads
        first_job = manager._jobs[first_id]
        first_job.completed_at = datetime.now(timezone.utc) - timedelta(
            seconds=settings.download_retention_seconds + 1
        )

        rejected = create_download(local_client)

        assert rejected.status_code == 429
        assert rejected.json()["error"]["code"] == "client_daily_quota"
        _assert_job_preserved(manager, first_job, status="completed")


def test_per_client_active_rejection_preserves_retained_job(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_retained_jobs=2,
        download_max_active_jobs=4,
        download_max_active_jobs_per_client=1,
    ) as local_client:
        victim = create_download(local_client)
        victim_id = victim.json()["job_id"]
        wait_for(local_client, victim_id, {"completed"})
        manager = local_client.app.state.downloads
        victim_job = manager._jobs[victim_id]

        downloader.wait_after_progress = True
        downloader.entered.clear()
        active = create_download(local_client)
        assert active.status_code == 202
        active_id = active.json()["job_id"]
        try:
            assert downloader.entered.wait(timeout=3)

            rejected = create_download(local_client)

            assert rejected.status_code == 429
            assert rejected.json()["error"]["code"] == "client_job_limit"
            _assert_job_preserved(manager, victim_job, status="completed")
        finally:
            downloader.release.set()
            local_client.delete(f"/api/downloads/{active_id}")


def test_global_active_rejection_preserves_retained_job(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_retained_jobs=2,
        download_max_active_jobs=1,
        download_max_active_jobs_per_client=10,
    ) as local_client:
        victim = create_download(local_client)
        victim_id = victim.json()["job_id"]
        wait_for(local_client, victim_id, {"completed"})
        manager = local_client.app.state.downloads
        victim_job = manager._jobs[victim_id]

        downloader.wait_after_progress = True
        downloader.entered.clear()
        active = create_download(local_client)
        assert active.status_code == 202
        active_id = active.json()["job_id"]
        try:
            assert downloader.entered.wait(timeout=3)

            rejected = create_download(local_client)

            assert rejected.status_code == 429
            assert rejected.json()["error"]["code"] == "too_many_jobs"
            _assert_job_preserved(manager, victim_job, status="completed")
        finally:
            downloader.release.set()
            local_client.delete(f"/api/downloads/{active_id}")


def test_retained_capacity_rejection_leaves_existing_job_untouched(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_retained_jobs=1,
    ) as local_client:
        first = create_download(local_client)
        first_id = first.json()["job_id"]
        capability = first.headers["x-tubemax-capability"]
        wait_for(local_client, first_id, {"completed"})
        manager = local_client.app.state.downloads
        first_job = manager._jobs[first_id]

        manager.begin_delivery(first_id, capability, client_key="test-client")
        try:
            rejected = create_download(local_client)
        finally:
            manager.end_delivery(first_id, client_key="test-client")

        assert rejected.status_code == 429
        assert rejected.json()["error"]["code"] == "server_busy"
        _assert_job_preserved(manager, first_job, status="completed")


def test_storage_capacity_rejection_preserves_retained_job(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = tiny_video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_retained_jobs=1,
        download_max_total_bytes=len(downloader.content),
    ) as local_client:
        first = create_download(local_client)
        first_id = first.json()["job_id"]
        wait_for(local_client, first_id, {"completed"})
        manager = local_client.app.state.downloads
        first_job = manager._jobs[first_id]

        rejected = create_download(local_client)

        assert rejected.status_code == 507
        assert rejected.json()["error"]["code"] == "storage_quota_exceeded"
        _assert_job_preserved(manager, first_job, status="completed")


def test_download_creation_rate_limit(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        client_download_requests=1,
        client_rate_window_seconds=60,
    ) as local_client:
        first = create_download(local_client)
        wait_for(local_client, first.json()["job_id"], {"completed"})

        second = create_download(local_client)

        assert second.status_code == 429
        assert second.json()["error"]["code"] == "rate_limited"
        assert int(second.headers["retry-after"]) >= 1


def test_untrusted_peer_cannot_spoof_client_ip() -> None:
    scope = {
        "type": "http",
        "client": ("203.0.113.9", 1234),
        "headers": [(b"x-real-ip", b"1.2.3.4")],
    }

    assert resolve_client_ip(scope, ["127.0.0.1"]) == "203.0.113.9"


def test_trusted_proxy_uses_overwritten_forwarding_headers() -> None:
    scope = {
        "type": "http",
        "client": ("127.0.0.1", 1234),
        "headers": [
            (b"x-real-ip", b"198.51.100.7"),
            (b"x-forwarded-for", b"1.2.3.4, 198.51.100.7"),
        ],
    }

    assert resolve_client_ip(scope, ["127.0.0.1"]) == "198.51.100.7"


def test_request_body_middleware_stops_reading_at_the_limit() -> None:
    received = 0
    sent = []

    async def app(scope, receive, send):
        raise AssertionError("oversized request reached the app")

    async def receive():
        nonlocal received
        received += 1
        return {"type": "http.request", "body": b"x" * 8, "more_body": True}

    async def send(message):
        sent.append(message)

    middleware = RequestBodyLimitMiddleware(app, max_body_bytes=10)
    asyncio.run(
        middleware(
            {"type": "http", "headers": []},
            receive,
            send,
        )
    )

    assert received == 2
    assert sent[0]["status"] == 413


def test_oversized_body_gets_413_without_reaching_analysis(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        max_request_body_bytes=1024,
    ) as local_client:
        oversized = b"{" + b"x" * 2000 + b"}"
        response = local_client.post(
            "/api/analyze",
            content=oversized,
            headers={"content-type": "application/json"},
        )

        assert response.status_code == 413
        assert response.json()["error"]["code"] == "request_too_large"
        assert engine.calls == []


def test_valid_body_at_the_configured_limit_is_accepted(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()
    body = json.dumps({"url": VIDEO_URL, "mode": "video"})
    body += " " * (1024 - len(body))
    assert len(body) == 1024

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        max_request_body_bytes=1024,
    ) as local_client:
        response = local_client.post(
            "/api/analyze",
            content=body,
            headers={"content-type": "application/json"},
        )

        assert response.status_code == 200


def test_body_one_byte_over_the_configured_limit_is_rejected(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()
    body = json.dumps({"url": VIDEO_URL, "mode": "video"})
    body += " " * (1025 - len(body))
    assert len(body) == 1025

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        max_request_body_bytes=1024,
    ) as local_client:
        response = local_client.post(
            "/api/analyze",
            content=body,
            headers={"content-type": "application/json"},
        )

        assert response.status_code == 413
        assert response.json()["error"]["code"] == "request_too_large"
        assert engine.calls == []


def test_maximum_supported_url_is_validated(client, settings, engine, downloader, tools_available):
    engine.default_video = video_info()
    padding = 2048 - len(VIDEO_URL) - len("&x=")
    url = f"{VIDEO_URL}&x={'a' * padding}"

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        max_request_body_bytes=4096,
    ) as local_client:
        assert len(url) == 2048
        assert post_analyze(local_client, url).status_code == 200


def test_retained_jobs_are_evicted_before_the_limit_is_exceeded(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_retained_jobs=2,
        download_max_active_jobs_per_client=10,
    ) as local_client:
        first = create_download(local_client)
        first_id = first.json()["job_id"]
        wait_for(local_client, first_id, {"completed"})

        second = create_download(local_client)
        second_id = second.json()["job_id"]
        wait_for(local_client, second_id, {"completed"})

        third = create_download(local_client)
        third_id = third.json()["job_id"]
        wait_for(local_client, third_id, {"completed"})

        assert len(local_client.app.state.downloads._jobs) == 2
        assert local_client.get(f"/api/downloads/{first_id}").status_code == 404


def test_active_jobs_cannot_be_evicted_by_the_retained_cap(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()
    downloader.wait_after_progress = True

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_concurrency=1,
        download_max_active_jobs=4,
        download_max_active_jobs_per_client=10,
        download_max_retained_jobs=1,
    ) as local_client:
        first = create_download(local_client)
        assert first.status_code == 202
        assert downloader.entered.wait(timeout=3)

        second = create_download(local_client)

        assert second.status_code == 429
        assert second.json()["error"]["code"] == "server_busy"

        local_client.delete(f"/api/downloads/{first.json()['job_id']}")
        downloader.release.set()


def test_queue_wait_is_bounded(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()
    downloader.wait_after_progress = True

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_concurrency=1,
        download_max_active_jobs=4,
        download_max_active_jobs_per_client=10,
        download_queue_timeout_seconds=0.05,
    ) as local_client:
        first = create_download(local_client)
        assert downloader.entered.wait(timeout=3)
        second = create_download(local_client)
        second_id = second.json()["job_id"]

        failed = wait_for(local_client, second_id, {"failed"})

        assert failed["error"]["code"] == "queue_timeout"
        local_client.delete(f"/api/downloads/{first.json()['job_id']}")
        downloader.release.set()


def test_download_playlist_work_limit_is_configurable(
    client, settings, engine, downloader, tools_available
):
    entries = [
        {
            "id": f"vid{number:08d}",
            "title": f"Item {number}",
            "url": f"https://www.youtube.com/watch?v=vid{number:08d}",
        }
        for number in range(1, 4)
    ]
    engine.playlist_result = playlist_info(entries=entries, playlist_count=3)

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_playlist_items=2,
    ) as local_client:
        response = local_client.post(
            "/api/downloads",
            json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
        )
        snapshot = wait_for(local_client, response.json()["job_id"], {"failed"})

        assert snapshot["error"]["code"] == "playlist_too_large"
        assert "limited to 2" in snapshot["error"]["message"]
        assert downloader.calls == []


def test_per_job_storage_limit_rejects_before_download(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_job_bytes=10,
    ) as local_client:
        response = create_download(local_client)
        snapshot = wait_for(local_client, response.json()["job_id"], {"failed"})

        assert snapshot["error"]["code"] == "storage_quota_exceeded"
        assert downloader.calls == []


def test_unknown_size_download_is_stopped_by_the_storage_watchdog(
    client, settings, engine, tools_available
):
    engine.default_video = tiny_video_info()
    app = create_app(
        settings.model_copy(
            update={
                "download_max_job_bytes": 100,
                "download_storage_watch_interval_seconds": 0.05,
            }
        ),
        tool_detector=lambda _: tools_available,
        media_engine=engine,
        download_executor=GrowingExecutor(),
    )

    with TestClient(app) as local_client:
        response = create_download(local_client)
        snapshot = wait_for(local_client, response.json()["job_id"], {"failed"})

        assert snapshot["error"]["code"] == "storage_quota_exceeded"
        assert local_client.app.state.downloads._jobs[snapshot["job_id"]].workspace is None


def test_unknown_size_download_is_stopped_by_the_aggregate_watchdog(
    client, settings, engine, tools_available
):
    engine.default_video = tiny_video_info()
    app = create_app(
        settings.model_copy(
            update={
                "download_max_job_bytes": 0,
                "download_max_total_bytes": 100,
                "download_storage_watch_interval_seconds": 0.05,
            }
        ),
        tool_detector=lambda _: tools_available,
        media_engine=engine,
        download_executor=GrowingExecutor(),
    )

    with TestClient(app) as local_client:
        response = create_download(local_client)
        snapshot = wait_for(local_client, response.json()["job_id"], {"failed"})

        assert snapshot["error"]["code"] == "storage_quota_exceeded"
        assert local_client.app.state.downloads._jobs[snapshot["job_id"]].workspace is None


def test_unknown_size_workspace_obeys_client_quota_and_preserves_completed_job(
    settings, engine, downloader, tools_available
):
    engine.default_video = tiny_video_info()
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_stored_bytes_per_client=100,
        download_max_job_bytes=1000,
        download_storage_watch_interval_seconds=0.05,
    ) as local_client:
        completed_response = create_download(local_client)
        completed = wait_for(
            local_client, completed_response.json()["job_id"], {"completed"}
        )
        manager = local_client.app.state.downloads
        completed_job = manager._jobs[completed["job_id"]]
        completed_path = completed_job.workspace / manager._manifest_stored_name(
            completed_job.files[0]
        )
        original_stored_bytes = completed_job.stored_bytes

        # No reported expected size means this workspace has no byte
        # reservation; the watchdog must enforce the client cap from scans.
        engine.default_video = video_info(
            formats=[
                {
                    "format_id": "22",
                    "ext": "mp4",
                    "vcodec": "avc1.64001F",
                    "acodec": "mp4a.40.2",
                    "width": 1280,
                    "height": 720,
                    "fps": 30,
                    "protocol": "https",
                }
            ]
        )
        manager._executor = GrowingExecutor()
        active_response = create_download(local_client)
        active = wait_for(
            local_client, active_response.json()["job_id"], {"failed"}
        )

        assert active["error"]["code"] == "storage_quota_exceeded"
        active_job = manager._jobs[active["job_id"]]
        assert active_job.workspace is None
        assert active_job.reserved_bytes == 0
        assert manager._reserved_bytes == 0
        assert completed_job.status == "completed"
        assert completed_job.stored_bytes == original_stored_bytes
        assert completed_path.is_file()
        assert manager._used_bytes == original_stored_bytes
        assert manager._client_stored_bytes(completed_job.client_key) == (
            original_stored_bytes
        )


def test_archive_respects_disk_reserve(
    client, settings, engine, downloader, tools_available, monkeypatch
):
    engine.playlist_result = playlist_info(entries=[
        {
            "id": "vid00000001",
            "title": "Item 1",
            "url": "https://www.youtube.com/watch?v=vid00000001",
        }
    ], playlist_count=1)
    engine.video_results["https://www.youtube.com/watch?v=vid00000001"] = video_info(
        id="vid00000001",
        title="Item 1",
        webpage_url="https://www.youtube.com/watch?v=vid00000001",
    )

    response = client.post(
        "/api/downloads",
        json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
    )
    snapshot = wait_for(client, response.json()["job_id"], {"completed"})

    monkeypatch.setattr(
        "app.services.download_storage.shutil.disk_usage",
        lambda _: DISK(100, 99, 1),
    )

    archive = client.get(f"/api/downloads/{snapshot['job_id']}/archive")
    assert archive.status_code == 507
    assert archive.json()["error"]["code"] == "insufficient_disk_space"


def test_archive_respects_aggregate_storage_quota(
    client, settings, engine, downloader, tools_available
):
    engine.playlist_result = playlist_info(entries=[
        {
            "id": "vid00000001",
            "title": "Item 1",
            "url": "https://www.youtube.com/watch?v=vid00000001",
        }
    ], playlist_count=1)
    engine.video_results["https://www.youtube.com/watch?v=vid00000001"] = video_info(
        id="vid00000001",
        title="Item 1",
        webpage_url="https://www.youtube.com/watch?v=vid00000001",
        formats=[
            {
                "format_id": "22",
                "ext": "mp4",
                "vcodec": "avc1.64001F",
                "acodec": "mp4a.40.2",
                "width": 1280,
                "height": 720,
                "fps": 30,
                "filesize": 8,
                "protocol": "https",
            }
        ],
    )
    downloader.content = b"12345678"

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_total_bytes=10,
    ) as local_client:
        response = local_client.post(
            "/api/downloads",
            json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
        )
        snapshot = wait_for(local_client, response.json()["job_id"], {"completed"})

        archive = local_client.get(f"/api/downloads/{snapshot['job_id']}/archive")
        assert archive.status_code == 507
        assert archive.json()["error"]["code"] == "storage_quota_exceeded"


def test_archive_respects_per_client_quota_and_cleans_rejected_output(
    settings, engine, downloader, tools_available
):
    configure_small_playlist_item(engine)
    downloader.content = b"12345678"

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_stored_bytes_per_client=300,
    ) as local_client:
        created = local_client.post(
            "/api/downloads",
            json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
        )
        snapshot = wait_for(local_client, created.json()["job_id"], {"completed"})
        manager = local_client.app.state.downloads
        job = manager._jobs[snapshot["job_id"]]
        response = local_client.get(f"/api/downloads/{snapshot['job_id']}/archive")

        assert response.status_code == 507
        assert response.json()["error"]["code"] == "storage_quota_exceeded"
        assert job.archive_bytes == job.archive_reserved_bytes == 0
        assert manager._reserved_bytes == 0
        assert not (job.workspace / "archive.zip").exists()
        assert not (job.workspace / "archive.zip.tmp").exists()
        assert manager._client_stored_bytes(job.client_key) == job.stored_bytes


def test_concurrent_archives_reserve_per_client_capacity_atomically(
    settings, engine, downloader, tools_available, monkeypatch
):
    configure_small_playlist_item(engine)
    downloader.content = b"12345678"
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_stored_bytes_per_client=700,
    ) as local_client:
        job_ids = []
        for _ in range(2):
            created = local_client.post(
                "/api/downloads",
                json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
            )
            job_ids.append(created.json()["job_id"])
        for job_id in job_ids:
            wait_for(local_client, job_id, {"completed"})

        entered = threading.Event()
        release = threading.Event()
        original = downloads_module.create_zip_archive

        def blocked(*args, **kwargs):
            entered.set()
            assert release.wait(timeout=5)
            return original(*args, **kwargs)

        monkeypatch.setattr(downloads_module, "create_zip_archive", blocked)
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                first = pool.submit(
                    local_client.get, f"/api/downloads/{job_ids[0]}/archive"
                )
                assert entered.wait(timeout=3)
                manager = local_client.app.state.downloads
                assert manager._reserved_bytes > 0
                rejected = local_client.get(f"/api/downloads/{job_ids[1]}/archive")
                assert rejected.status_code == 507
                assert rejected.json()["error"]["code"] == "storage_quota_exceeded"
                assert manager._reserved_bytes > 0
            finally:
                release.set()
            assert first.result(timeout=5).status_code == 200

        manager = local_client.app.state.downloads
        first_job, second_job = (manager._jobs[job_id] for job_id in job_ids)
        assert manager._reserved_bytes == 0
        assert first_job.archive_bytes > 0
        assert first_job.archive_reserved_bytes == second_job.archive_reserved_bytes == 0
        assert manager._client_stored_bytes(first_job.client_key) == (
            first_job.stored_bytes + first_job.archive_bytes + second_job.stored_bytes
        )


def test_archive_reservation_limits_concurrent_unknown_workspace_growth(
    settings, engine, downloader, tools_available, monkeypatch
):
    configure_small_playlist_item(engine)
    downloader.content = b"12345678"
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_stored_bytes_per_client=10000,
        download_max_total_bytes=500,
        download_max_job_bytes=1000,
        download_storage_watch_interval_seconds=0.05,
    ) as local_client:
        created = local_client.post(
            "/api/downloads",
            json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
        )
        completed = wait_for(local_client, created.json()["job_id"], {"completed"})
        manager = local_client.app.state.downloads
        completed_job = manager._jobs[completed["job_id"]]
        entered = threading.Event()
        release = threading.Event()
        original = downloads_module.create_zip_archive

        def blocked(*args, **kwargs):
            entered.set()
            assert release.wait(timeout=5)
            return original(*args, **kwargs)

        monkeypatch.setattr(downloads_module, "create_zip_archive", blocked)
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                archive_request = pool.submit(
                    local_client.get,
                    f"/api/downloads/{completed['job_id']}/archive",
                )
                assert entered.wait(timeout=3)
                assert completed_job.archive_reserved_bytes > 0

                engine.default_video = video_info(
                    formats=[
                        {
                            "format_id": "22",
                            "ext": "mp4",
                            "vcodec": "avc1.64001F",
                            "acodec": "mp4a.40.2",
                            "width": 1280,
                            "height": 720,
                            "fps": 30,
                            "protocol": "https",
                        }
                    ]
                )
                manager._executor = GrowingExecutor()
                active_response = create_download(local_client)
                active = wait_for(
                    local_client,
                    active_response.json()["job_id"],
                    {"failed"},
                )
                active_job = manager._jobs[active["job_id"]]
                assert active["error"]["code"] == "storage_quota_exceeded"
                assert active_job.workspace is None
                assert active_job.reserved_bytes == 0
                assert completed_job.status == "completed"
                assert manager._client_stored_bytes(completed_job.client_key) <= 10000
            finally:
                release.set()
            assert archive_request.result(timeout=5).status_code == 200

        assert manager._reserved_bytes == 0
        assert completed_job.archive_reserved_bytes == 0
        assert completed_job.archive_bytes > 0


def test_archive_success_counts_archive_and_media_for_client(
    client, engine, downloader
):
    configure_one_item_playlist(engine)
    downloader.content = b"12345678"
    created = client.post(
        "/api/downloads",
        json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
    )
    snapshot = wait_for(client, created.json()["job_id"], {"completed"})
    manager = client.app.state.downloads
    job = manager._jobs[snapshot["job_id"]]

    response = client.get(f"/api/downloads/{snapshot['job_id']}/archive")

    assert response.status_code == 200
    assert job.archive_bytes == len(response.content)
    assert manager._client_stored_bytes(job.client_key) == (
        job.stored_bytes + job.archive_bytes + job.reserved_bytes
    )
    assert manager._used_bytes == job.stored_bytes + job.archive_bytes

    # A workspace scan of already-committed bytes must not add those bytes a
    # second time. Unreserved growth beyond the committed floor is counted.
    accounted = manager._client_stored_bytes(job.client_key)
    manager._active_workspace_bytes[job.job_id] = job.stored_bytes
    assert manager._client_stored_bytes(job.client_key) == accounted
    manager._active_workspace_bytes[job.job_id] += 50
    assert manager._client_stored_bytes(job.client_key) == accounted + 50
    manager._active_workspace_bytes.pop(job.job_id)


def test_archive_generation_concurrency_is_bounded(
    client, settings, engine, downloader, tools_available, monkeypatch
):
    configure_one_item_playlist(engine)

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        archive_max_concurrent=1,
        archive_wait_timeout_seconds=0.05,
    ) as local_client:
        first = local_client.post(
            "/api/downloads",
            json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
        )
        second = local_client.post(
            "/api/downloads",
            json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
        )
        first_id = first.json()["job_id"]
        second_id = second.json()["job_id"]
        wait_for(local_client, first_id, {"completed"})
        wait_for(local_client, second_id, {"completed"})

        import app.services.downloads as downloads_module

        original = downloads_module.create_zip_archive
        entered = threading.Event()
        release = threading.Event()

        def blocked(*args, **kwargs):
            entered.set()
            assert release.wait(timeout=5)
            return original(*args, **kwargs)

        monkeypatch.setattr(downloads_module, "create_zip_archive", blocked)

        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                first_archive = pool.submit(
                    local_client.get,
                    f"/api/downloads/{first_id}/archive",
                )
                assert entered.wait(timeout=3)
                second_archive = local_client.get(
                    f"/api/downloads/{second_id}/archive"
                )
                assert second_archive.status_code == 429
                assert second_archive.json()["error"]["code"] == "archive_busy"
                assert int(second_archive.headers["retry-after"]) >= 1
            finally:
                release.set()

            assert first_archive.result(timeout=5).status_code == 200


def test_repeated_archive_requests_reuse_the_cached_archive(
    client, settings, engine, downloader, tools_available, monkeypatch
):
    engine.playlist_result = playlist_info(entries=[
        {
            "id": "vid00000001",
            "title": "Item 1",
            "url": "https://www.youtube.com/watch?v=vid00000001",
        }
    ], playlist_count=1)
    engine.video_results["https://www.youtube.com/watch?v=vid00000001"] = video_info(
        id="vid00000001",
        title="Item 1",
        webpage_url="https://www.youtube.com/watch?v=vid00000001",
    )

    response = client.post(
        "/api/downloads",
        json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
    )
    snapshot = wait_for(client, response.json()["job_id"], {"completed"})

    import app.services.downloads as downloads_module

    original = downloads_module.create_zip_archive
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(downloads_module, "create_zip_archive", counted)

    first = client.get(f"/api/downloads/{snapshot['job_id']}/archive")
    second = client.get(f"/api/downloads/{snapshot['job_id']}/archive")

    assert first.status_code == second.status_code == 200
    assert len(calls) == 1


def test_single_instance_lock_is_shared_only_inside_one_process(tmp_path) -> None:
    path = tmp_path / ".tubemax.lock"
    first = SingleInstanceLock(path)
    second = SingleInstanceLock(path)

    first.acquire()
    second.acquire()
    assert first.acquired and second.acquired

    second.release()
    assert first.acquired
    first.release()
    assert not first.acquired


def test_single_instance_lock_blocks_a_separate_process(tmp_path) -> None:
    path = tmp_path / ".tubemax.lock"
    backend_dir = Path(__file__).resolve().parents[1]
    script = """
import sys
from pathlib import Path
from app.services.single_instance import SingleInstanceLock

lock = SingleInstanceLock(Path(sys.argv[1]))
try:
    lock.acquire()
except RuntimeError:
    raise SystemExit(0)
else:
    lock.release()
    raise SystemExit(3)
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(backend_dir)

    lock = SingleInstanceLock(path)
    lock.acquire()
    try:
        blocked = subprocess.run(
            [sys.executable, "-c", script, str(path)],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    finally:
        lock.release()

    after_release = subprocess.run(
        [sys.executable, "-c", script, str(path)],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert blocked.returncode == 0, blocked.stderr
    assert after_release.returncode == 3, after_release.stderr


def _completed_one_item_playlist(local_client: TestClient) -> tuple[str, str]:
    response = local_client.post(
        "/api/downloads",
        json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
    )
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    wait_for(local_client, job_id, {"completed"})
    return job_id, response.headers["x-tubemax-capability"]


def test_cancelled_archive_request_keeps_capacity_until_thread_exits(
    client, settings, engine, downloader, tools_available, monkeypatch
):
    configure_one_item_playlist(engine)

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        archive_max_concurrent=1,
    ) as local_client:
        job_id, capability = _completed_one_item_playlist(local_client)
        manager = local_client.app.state.downloads
        job = manager._jobs[job_id]

        original = downloads_module.create_zip_archive
        entered = threading.Event()
        release = threading.Event()

        def blocked(*args, **kwargs):
            entered.set()
            assert release.wait(timeout=5)
            return original(*args, **kwargs)

        monkeypatch.setattr(downloads_module, "create_zip_archive", blocked)

        async def start_request():
            return asyncio.create_task(manager.archive_for(job_id, capability))

        request_task = local_client.portal.call(start_request)
        try:
            assert entered.wait(timeout=3)

            async def cancel_request():
                request_task.cancel()
                with suppress(asyncio.CancelledError):
                    await request_task

            local_client.portal.call(cancel_request)

            job.completed_at = datetime.now(timezone.utc) - timedelta(seconds=120)
            local_client.portal.call(manager.cleanup_expired)

            # The request lease is gone, so the active worker task is what
            # keeps the workspace and archive capacity protected.
            assert manager._jobs.get(job_id) is job
            assert manager._archive_semaphore._value == 0
            assert job.archive_task is not None
            assert not job.archive_task.done()
        finally:
            release.set()

        async def wait_worker():
            task = job.archive_task
            if task is not None:
                with suppress(asyncio.CancelledError, Exception):
                    await task

        local_client.portal.call(wait_worker)

        assert manager._archive_semaphore._value == 1
        assert job.archive_result is not None
        assert job.archive_result.path.is_file()
        assert not (job.workspace / "archive.zip.tmp").exists()


def test_concurrent_same_job_archives_share_one_worker_and_hold_eviction(
    client, settings, engine, downloader, tools_available, monkeypatch
):
    configure_one_item_playlist(engine)

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        archive_max_concurrent=1,
    ) as local_client:
        job_id, capability = _completed_one_item_playlist(local_client)
        manager = local_client.app.state.downloads
        job = manager._jobs[job_id]

        original = downloads_module.create_zip_archive
        entered = threading.Event()
        release = threading.Event()
        calls: list[int] = []

        def counted(*args, **kwargs):
            calls.append(1)
            entered.set()
            assert release.wait(timeout=5)
            return original(*args, **kwargs)

        monkeypatch.setattr(downloads_module, "create_zip_archive", counted)

        async def start_requests():
            return [
                asyncio.create_task(manager.archive_for(job_id, capability))
                for _ in range(2)
            ]

        tasks = local_client.portal.call(start_requests)
        try:
            assert entered.wait(timeout=3)
            deadline = time.monotonic() + 3
            while job.archive_requests < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert job.archive_requests == 2

            job.completed_at = datetime.now(timezone.utc) - timedelta(seconds=120)
            local_client.portal.call(manager.cleanup_expired)
            assert manager._jobs.get(job_id) is job
        finally:
            release.set()

        async def gather():
            return await asyncio.gather(*tasks)

        results = local_client.portal.call(gather)

        assert len(results) == 2
        assert len(calls) == 1
        assert results[0].path == results[1].path
        assert results[0].path.is_file()
        assert manager._archive_semaphore._value == 1


def test_cancelled_archive_worker_cleans_temp_and_result(
    client, settings, engine, downloader, tools_available, monkeypatch
):
    configure_one_item_playlist(engine)

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        archive_max_concurrent=1,
    ) as local_client:
        job_id, capability = _completed_one_item_playlist(local_client)
        manager = local_client.app.state.downloads
        job = manager._jobs[job_id]
        workspace = job.workspace

        original = downloads_module.create_zip_archive
        entered = threading.Event()
        release = threading.Event()

        def blocked(*args, **kwargs):
            (workspace / "archive.zip.tmp").write_bytes(b"partial")
            entered.set()
            assert release.wait(timeout=5)
            return original(*args, **kwargs)

        monkeypatch.setattr(downloads_module, "create_zip_archive", blocked)

        async def start_worker():
            return manager._start_archive_worker(job)

        worker = local_client.portal.call(start_worker)
        try:
            assert entered.wait(timeout=3)

            async def cancel_worker():
                worker.cancel()

            local_client.portal.call(cancel_worker)
            release.set()

            async def wait_worker():
                with suppress(asyncio.CancelledError, Exception):
                    await worker

            local_client.portal.call(wait_worker)
        finally:
            release.set()

        assert manager._archive_semaphore._value == 1
        assert job.archive_result is None
        assert not (workspace / "archive.zip.tmp").exists()
        assert not (workspace / "archive.zip").exists()
def test_shutdown_deadline_does_not_release_a_blocked_archive_worker(
    client, settings, engine, downloader, tools_available, monkeypatch
):
    configure_one_item_playlist(engine)

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        archive_max_concurrent=1,
        shutdown_timeout_seconds=1.0,
    ) as local_client:
        job_id, _ = _completed_one_item_playlist(local_client)
        manager = local_client.app.state.downloads
        job = manager._jobs[job_id]
        workspace = job.workspace
        assert workspace is not None

        original = downloads_module.create_zip_archive
        entered = threading.Event()
        release = threading.Event()

        def blocked(*args, **kwargs):
            entered.set()
            assert release.wait(timeout=5)
            return original(*args, **kwargs)

        monkeypatch.setattr(downloads_module, "create_zip_archive", blocked)

        async def start_worker():
            return manager._start_archive_worker(job)

        worker = local_client.portal.call(start_worker)
        assert entered.wait(timeout=3)

        async def shutdown():
            started = time.monotonic()
            await manager.shutdown()
            return time.monotonic() - started

        elapsed = local_client.portal.call(shutdown)
        assert elapsed < 2.0
        assert not worker.done()
        assert manager._archive_semaphore._value == 0
        assert manager._instance_lock.acquired
        assert workspace.is_dir()

        release.set()

        async def wait_worker():
            with suppress(asyncio.CancelledError, Exception):
                await worker

        local_client.portal.call(wait_worker)
        assert manager._archive_semaphore._value == 1


def test_startup_reconciles_recent_and_stale_orphan_workspaces(
    settings, engine, downloader, tools_available
):
    downloads = settings.downloads_dir
    downloads.mkdir(parents=True, exist_ok=True)
    write_downloads_root_marker(downloads)
    recent = downloads / f"dl_{'a' * 32}"
    stale = downloads / f"dl_{'b' * 32}"
    recent.mkdir()
    stale.mkdir()
    (recent / "partial.bin").write_bytes(b"x" * 10)
    (stale / "partial.bin").write_bytes(b"y" * 20)
    old = time.time() - settings.download_retention_seconds * 2
    os.utime(stale, (old, old))

    engine.default_video = video_info()
    downloader.content = b"1234567890"

    with custom_client(settings, engine, downloader, tools_available) as local_client:
        manager = local_client.app.state.downloads
        assert downloads_root_is_managed(downloads)
        assert not recent.exists()
        assert not stale.exists()
        assert manager._used_bytes == 0

        response = create_download(local_client)
        wait_for(local_client, response.json()["job_id"], {"completed"})
        assert manager._used_bytes == len(downloader.content)


def test_startup_reconcile_preserves_a_live_job_workspace(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()
    downloader.wait_after_progress = True

    with custom_client(settings, engine, downloader, tools_available) as local_client:
        response = create_download(local_client)
        assert downloader.entered.wait(timeout=3)
        manager = local_client.app.state.downloads
        job = manager._jobs[response.json()["job_id"]]
        assert job.workspace is not None

        orphan = settings.downloads_dir / f"dl_{'c' * 32}"
        orphan.mkdir()
        (orphan / "partial.bin").write_bytes(b"z" * 10)

        manager._reconcile_orphan_workspaces()

        assert job.workspace.exists()
        assert not orphan.exists()

        local_client.delete(f"/api/downloads/{job.job_id}")
        downloader.release.set()


def test_new_downloads_root_gets_versioned_marker(
    settings, engine, downloader, tools_available
):
    with custom_client(settings, engine, downloader, tools_available):
        marker = settings.downloads_dir / DOWNLOADS_ROOT_MARKER_NAME
        assert marker.is_file()
        assert downloads_root_is_managed(settings.downloads_dir)
        payload = json.loads(marker.read_text(encoding="utf-8"))
        assert payload["version"] == 1
        assert payload["kind"] == "tubemax-downloads-root"


def test_existing_empty_downloads_root_is_not_auto_marked(
    settings, engine, downloader, tools_available
):
    downloads = settings.downloads_dir
    downloads.mkdir(parents=True, exist_ok=True)

    with custom_client(settings, engine, downloader, tools_available) as local_client:
        manager = local_client.app.state.downloads
        assert downloads.is_dir()
        assert not (downloads / DOWNLOADS_ROOT_MARKER_NAME).exists()
        assert manager._used_bytes == 0


def test_unmarked_downloads_root_preserves_unrelated_files(
    settings, engine, downloader, tools_available
):
    downloads = settings.downloads_dir
    downloads.mkdir(parents=True, exist_ok=True)
    sentinel = downloads / "unrelated-sentinel.txt"
    sentinel.write_text("do not delete", encoding="utf-8")
    orphan = downloads / f"dl_{'d' * 32}"
    orphan.mkdir()
    (orphan / "partial.bin").write_bytes(b"partial")

    with custom_client(settings, engine, downloader, tools_available):
        assert sentinel.read_text(encoding="utf-8") == "do not delete"
        assert orphan.is_dir()
        assert (orphan / "partial.bin").is_file()
        assert not (downloads / DOWNLOADS_ROOT_MARKER_NAME).exists()


@pytest.mark.parametrize(
    "marker_text",
    [
        "",
        "{not json",
        "[]",
        '{"kind":"wrong-kind","version":1}',
        '{"kind":"tubemax-downloads-root","version":999}',
        '{"kind":"tubemax-downloads-root"}',
    ],
)
def test_invalid_downloads_root_marker_preserves_files(
    settings, engine, downloader, tools_available, marker_text
):
    downloads = settings.downloads_dir
    downloads.mkdir(parents=True, exist_ok=True)
    marker = downloads / DOWNLOADS_ROOT_MARKER_NAME
    marker.write_text(marker_text, encoding="utf-8")
    sentinel = downloads / "unrelated-sentinel.txt"
    sentinel.write_text("do not delete", encoding="utf-8")
    orphan = downloads / f"dl_{'e' * 32}"
    orphan.mkdir()
    (orphan / "partial.bin").write_bytes(b"partial")

    with custom_client(settings, engine, downloader, tools_available):
        assert sentinel.read_text(encoding="utf-8") == "do not delete"
        assert orphan.is_dir()
        assert (orphan / "partial.bin").is_file()
        assert marker.read_text(encoding="utf-8") == marker_text


def test_symlinked_downloads_root_preserves_outside_files(
    settings, engine, downloader, tools_available, tmp_path
):
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "unrelated-sentinel.txt"
    sentinel.write_text("do not delete", encoding="utf-8")
    orphan = outside / f"dl_{'f' * 32}"
    orphan.mkdir()
    (orphan / "partial.bin").write_bytes(b"partial")

    downloads = settings.downloads_dir
    downloads.parent.mkdir(parents=True, exist_ok=True)
    make_directory_link(downloads, outside)

    with custom_client(settings, engine, downloader, tools_available):
        assert sentinel.read_text(encoding="utf-8") == "do not delete"
        assert orphan.is_dir()
        assert (orphan / "partial.bin").is_file()
        assert not (outside / DOWNLOADS_ROOT_MARKER_NAME).exists()


def test_symlinked_marker_is_rejected_and_preserves_files(
    settings, engine, downloader, tools_available, tmp_path
):
    downloads = settings.downloads_dir
    downloads.mkdir(parents=True, exist_ok=True)
    outside_marker = tmp_path / "outside-marker.json"
    outside_marker.write_text(
        '{"kind":"tubemax-downloads-root","version":1}',
        encoding="utf-8",
    )
    marker = downloads / DOWNLOADS_ROOT_MARKER_NAME
    try:
        marker.symlink_to(outside_marker)
    except (OSError, NotImplementedError):
        pytest.skip("file symlinks are not supported on this platform")

    sentinel = downloads / "unrelated-sentinel.txt"
    sentinel.write_text("do not delete", encoding="utf-8")
    orphan = downloads / f"dl_{'1' * 32}"
    orphan.mkdir()
    (orphan / "partial.bin").write_bytes(b"partial")

    with custom_client(settings, engine, downloader, tools_available):
        assert marker.is_symlink()
        assert sentinel.read_text(encoding="utf-8") == "do not delete"
        assert orphan.is_dir()
        assert (orphan / "partial.bin").is_file()


def test_managed_root_cleans_only_job_workspaces(
    settings, engine, downloader, tools_available
):
    downloads = settings.downloads_dir
    downloads.mkdir(parents=True, exist_ok=True)
    write_downloads_root_marker(downloads)
    sentinel = downloads / "unrelated-sentinel.txt"
    sentinel.write_text("do not delete", encoding="utf-8")
    unrelated_dir = downloads / "unrelated-directory"
    unrelated_dir.mkdir()
    (unrelated_dir / "data.bin").write_bytes(b"keep")
    orphan = downloads / f"dl_{'2' * 32}"
    orphan.mkdir()
    (orphan / "partial.bin").write_bytes(b"remove")

    with custom_client(settings, engine, downloader, tools_available):
        assert not orphan.exists()
        assert sentinel.read_text(encoding="utf-8") == "do not delete"
        assert (unrelated_dir / "data.bin").read_bytes() == b"keep"


def test_job_named_symlink_is_unlinked_without_following(
    settings, engine, downloader, tools_available, tmp_path
):
    downloads = settings.downloads_dir
    downloads.mkdir(parents=True, exist_ok=True)
    write_downloads_root_marker(downloads)
    outside = tmp_path / "outside-job"
    outside.mkdir()
    sentinel = outside / "unrelated-sentinel.txt"
    sentinel.write_text("do not delete", encoding="utf-8")

    link = downloads / f"dl_{'3' * 32}"
    make_directory_link(link, outside)

    with custom_client(settings, engine, downloader, tools_available):
        assert not os.path.lexists(link)
        assert sentinel.read_text(encoding="utf-8") == "do not delete"


def test_storage_watchdog_fails_closed_after_repeated_scan_errors(
    client, settings, engine, tools_available, monkeypatch
):
    engine.default_video = tiny_video_info()

    with custom_client(
        settings,
        engine,
        GrowingExecutor(),
        tools_available,
        download_max_job_bytes=100,
        download_storage_watch_interval_seconds=0.05,
        download_storage_watch_max_failures=2,
    ) as local_client:
        def failed_scan(*args, **kwargs):
            raise OSError("simulated directory scan failure")

        monkeypatch.setattr(downloads_module, "_directory_size", failed_scan)

        response = create_download(local_client)
        snapshot = wait_for(local_client, response.json()["job_id"], {"failed"})
        manager = local_client.app.state.downloads
        job = manager._jobs[snapshot["job_id"]]

        assert snapshot["error"]["code"] == "storage_unavailable"
        assert job.storage_violation == "storage_unavailable"
        assert job.workspace is None
        assert snapshot["job_id"] not in manager._active_workspace_bytes


def test_download_creation_counts_active_workspace_bytes(
    client, settings, engine, downloader, tools_available
):
    engine.default_video = video_info()

    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_total_bytes=100,
    ) as local_client:
        manager = local_client.app.state.downloads
        manager._active_workspace_bytes["dl_other"] = 100

        response = create_download(local_client)

        assert response.status_code == 507
        assert response.json()["error"]["code"] == "storage_quota_exceeded"


def test_sliding_window_limiter_hard_bounds_unique_keys() -> None:
    limiter = SlidingWindowLimiter(1, 60, max_keys=4)

    for number in range(100):
        assert limiter.retry_after(f"client-{number}") == 0

    assert len(limiter._hits) <= 4
    assert limiter.retry_after("client-99") > 0


def test_download_tracking_hard_bounds_unique_client_keys(
    client, settings, engine, downloader, tools_available
):
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        client_max_tracked_keys=3,
    ) as local_client:
        manager = local_client.app.state.downloads

        for number in range(100):
            manager._record_client_job(f"198.51.100.{number}")

        assert len(manager._client_created) <= 3


def test_playlist_item_manifest_failure_rolls_back_file_and_accounting(
    client, settings, engine, downloader, tools_available, monkeypatch
):
    configure_one_item_playlist(engine)
    original = downloads_module.write_manifest
    calls = 0

    def failing_manifest(workspace, payload):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise AppError(
                "storage_unavailable",
                "Simulated manifest failure.",
                500,
            )
        original(workspace, payload)

    monkeypatch.setattr(downloads_module, "write_manifest", failing_manifest)

    with custom_client(settings, engine, downloader, tools_available) as local_client:
        response = local_client.post(
            "/api/downloads",
            json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
        )
        snapshot = wait_for(local_client, response.json()["job_id"], {"failed"})
        manager = local_client.app.state.downloads
        job = manager._jobs[snapshot["job_id"]]

        assert calls >= 1
        assert snapshot["job_id"] not in {
            child.name for child in settings.downloads_dir.iterdir()
        }
        assert job.files == []
        assert job.stored_bytes == 0
        assert manager._used_bytes == 0


def test_playlist_final_manifest_failure_discards_unpublished_files(
    client, settings, engine, downloader, tools_available, monkeypatch
):
    configure_one_item_playlist(engine)
    original = downloads_module.write_manifest
    calls = 0

    def failing_manifest(workspace, payload):
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise AppError(
                "storage_unavailable",
                "Simulated final manifest failure.",
                500,
            )
        original(workspace, payload)

    monkeypatch.setattr(downloads_module, "write_manifest", failing_manifest)

    with custom_client(settings, engine, downloader, tools_available) as local_client:
        response = local_client.post(
            "/api/downloads",
            json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
        )
        snapshot = wait_for(local_client, response.json()["job_id"], {"failed"})
        manager = local_client.app.state.downloads
        job = manager._jobs[snapshot["job_id"]]

        assert calls >= 2
        assert snapshot["error"]["code"] == "storage_unavailable"
        assert job.workspace is None
        assert job.files == []
        assert job.stored_bytes == 0
        assert manager._used_bytes == 0


def test_playlist_storage_commit_failure_rolls_back_file_and_accounting(
    client, settings, engine, downloader, tools_available, monkeypatch
):
    configure_one_item_playlist(engine)

    with custom_client(settings, engine, downloader, tools_available) as local_client:
        manager = local_client.app.state.downloads

        def failing_commit(job, size, *, item_index=None):
            raise AppError(
                "storage_quota_exceeded",
                "Simulated storage commit failure.",
                507,
            )

        monkeypatch.setattr(manager, "_commit_storage", failing_commit)
        response = local_client.post(
            "/api/downloads",
            json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
        )
        snapshot = wait_for(local_client, response.json()["job_id"], {"failed"})
        job = manager._jobs[snapshot["job_id"]]

        assert job.workspace is None
        assert job.files == []
        assert job.stored_bytes == 0
        assert manager._used_bytes == 0


def test_failure_manifest_failure_still_reaches_terminal_state(
    client, settings, engine, downloader, tools_available, monkeypatch
):
    configure_one_item_playlist(engine)

    with custom_client(settings, engine, downloader, tools_available) as local_client:
        job_id, capability = _completed_one_item_playlist(local_client)
        manager = local_client.app.state.downloads
        job = manager._jobs[job_id]
        assert job.files

        def failing_manifest(workspace, payload):
            raise AppError(
                "storage_unavailable",
                "Simulated failure-manifest failure.",
                500,
            )

        monkeypatch.setattr(downloads_module, "write_manifest", failing_manifest)
        job.status = "downloading"
        job.completed_at = None

        manager._fail(
            job,
            "storage_unavailable",
            "The playlist files could not be recorded.",
        )

        assert job.status == "failed"
        assert job.workspace is None
        assert job.files == []
        assert job.stored_bytes == 0
        assert manager._used_bytes == 0
        assert local_client.get(f"/api/downloads/{job_id}").json()["status"] == "failed"


def test_file_response_construction_failure_releases_delivery_lease(
    client, engine, downloader, monkeypatch
):
    engine.default_video = video_info()
    response = create_download(client)
    job_id = response.json()["job_id"]
    snapshot = wait_for(client, job_id, {"completed"})

    class BrokenResponse:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("simulated response construction failure")

    monkeypatch.setattr(downloads_api, "LeasedFileResponse", BrokenResponse)

    with pytest.raises(RuntimeError, match="simulated response construction"):
        client.get(
            f"/api/downloads/{job_id}/files/{snapshot['files'][0]['file_id']}"
        )

    manager = client.app.state.downloads
    assert manager._jobs[job_id].active_deliveries == 0
    assert manager.active_deliveries == 0
    assert manager._active_deliveries_by_client == {}


def test_archive_response_construction_failure_releases_delivery_lease(
    client, engine, downloader, monkeypatch
):
    configure_one_item_playlist(engine)
    response = client.post(
        "/api/downloads",
        json={"url": PLAYLIST_URL, "mode": "playlist", "container": "mp4"},
    )
    job_id = response.json()["job_id"]
    wait_for(client, job_id, {"completed"})

    class BrokenResponse:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("simulated response construction failure")

    monkeypatch.setattr(downloads_api, "LeasedFileResponse", BrokenResponse)

    with pytest.raises(RuntimeError, match="simulated response construction"):
        client.get(f"/api/downloads/{job_id}/archive")

    manager = client.app.state.downloads
    assert manager._jobs[job_id].active_deliveries == 0
    assert manager.active_deliveries == 0
    assert manager._active_deliveries_by_client == {}


def _completed_video(client: TestClient, engine) -> tuple[str, str]:
    engine.default_video = video_info()
    response = create_download(client)
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    wait_for(client, job_id, {"completed"})
    return job_id, response.headers["x-tubemax-capability"]


def test_delivery_capacity_is_global_per_client_and_released(
    client, settings, engine, downloader, tools_available
):
    with custom_client(
        settings,
        engine,
        downloader,
        tools_available,
        download_max_deliveries=2,
        download_max_deliveries_per_client=1,
    ) as local_client:
        first_id, first_capability = _completed_video(local_client, engine)
        second_id, second_capability = _completed_video(local_client, engine)
        manager = local_client.app.state.downloads

        manager.begin_delivery(first_id, first_capability, client_key="client-a")
        try:
            with pytest.raises(AppError) as client_error:
                manager.begin_delivery(
                    second_id, second_capability, client_key="client-a"
                )
            assert client_error.value.code == "delivery_busy"
            assert manager.active_deliveries == 1
            assert manager.client_delivery_count("client-a") == 1

            manager.begin_delivery(
                second_id, second_capability, client_key="client-b"
            )
            try:
                with pytest.raises(AppError) as global_error:
                    manager.begin_delivery(
                        first_id, first_capability, client_key="client-c"
                    )
                assert global_error.value.code == "delivery_busy"
                assert manager.active_deliveries == 2
                assert manager.client_delivery_count("client-c") == 0
            finally:
                manager.end_delivery(second_id, client_key="client-b")
        finally:
            manager.end_delivery(first_id, client_key="client-a")

        assert manager.active_deliveries == 0
        assert manager._active_deliveries_by_client == {}

        manager.begin_delivery(second_id, second_capability, client_key="client-a")
        manager.end_delivery(second_id, client_key="client-a")
        assert manager.active_deliveries == 0


def test_delivery_capacity_released_after_successful_file_and_archive(
    client, settings, engine, downloader, tools_available
):
    with custom_client(settings, engine, downloader, tools_available) as local_client:
        job_id, capability = _completed_video(local_client, engine)
        manager = local_client.app.state.downloads
        snapshot = local_client.get(f"/api/downloads/{job_id}").json()
        file_response = local_client.get(
            f"/api/downloads/{job_id}/files/{snapshot['files'][0]['file_id']}"
        )
        assert file_response.status_code == 200
        assert manager.active_deliveries == 0
        assert manager._active_deliveries_by_client == {}

        configure_one_item_playlist(engine)
        playlist_id, _ = _completed_one_item_playlist(local_client)
        archive_response = local_client.get(
            f"/api/downloads/{playlist_id}/archive"
        )
        assert archive_response.status_code == 200
        assert manager.active_deliveries == 0
        assert manager._active_deliveries_by_client == {}


def test_leased_file_response_releases_on_cancelled_stream(tmp_path):
    path = tmp_path / "file.bin"
    path.write_bytes(b"streamed-content")
    released: list[bool] = []
    response = downloads_api.LeasedFileResponse(
        path,
        media_type="application/octet-stream",
        filename="file.bin",
        release=lambda: released.append(True),
    )

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def run():
        body_started = asyncio.Event()

        async def send(message):
            if message["type"] == "http.response.body":
                body_started.set()
                await asyncio.Event().wait()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/file",
            "raw_path": b"/file",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"testserver")],
            "client": ("testclient", 1234),
            "server": ("testserver", 80),
        }
        task = asyncio.create_task(response(scope, receive, send))
        await asyncio.wait_for(body_started.wait(), timeout=3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())

    assert released == [True]
