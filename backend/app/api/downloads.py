"""Download job endpoints and the progress WebSocket."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable

from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from starlette.datastructures import Headers
from starlette.types import Receive, Scope, Send

from app.core.capabilities import JOB_COOKIE_NAME
from app.core.client import resolve_client_key
from app.core.errors import AppError
from app.core.websocket import (
    ControlFrameRateLimiter,
    WebSocketConnectionLimitError,
    WebSocketConnectionRegistry,
    origin_allowed,
)
from app.models.download import DownloadJobSnapshot, DownloadRequest
from app.services.downloads import DownloadManager

router = APIRouter(tags=["downloads"])

_WS_ORIGIN_DENIED = 4403
_WS_UNAUTHORIZED = 4404
_WS_LIMIT_REACHED = 4429


class LeasedFileResponse(FileResponse):
    """Release a workspace lease even when the client disconnects mid-stream."""

    def __init__(
        self,
        *args,
        release: Callable[[], None],
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()


def _manager(request: Request) -> DownloadManager:
    return request.app.state.downloads


def _presented_capability(
    headers: Headers,
    cookies: dict[str, str],
) -> str | None:
    """Read a bearer header first, otherwise the path-scoped job cookie.

    An explicit non-bearer Authorization header is treated as an invalid
    credential rather than silently falling back to a cookie.
    """
    authorization = headers.get("authorization")
    if authorization is not None:
        scheme, separator, value = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer":
            return None
        token = value.strip()
        return token or None
    token = cookies.get(JOB_COOKIE_NAME)
    return token.strip() if isinstance(token, str) and token.strip() else None


def _begin_delivery(
    manager: DownloadManager,
    *,
    job_id: str,
    capability: str | None,
    client_key: str,
) -> Callable[[], None]:
    """Acquire delivery capacity and return an idempotent release callback."""
    manager.begin_delivery(job_id, capability, client_key=client_key)
    released = False

    def release() -> None:
        nonlocal released
        if released:
            return
        released = True
        manager.end_delivery(job_id, client_key=client_key)

    return release


def _set_job_capability_cookies(
    response: Response,
    *,
    job_id: str,
    capability: str,
    secure: bool,
) -> None:
    """Give the browser path-scoped cookies for REST and WebSocket requests.

    A distinct path per job means one job's capability is not sent to another
    job's endpoints, and normal anchor downloads and WebSocket handshakes both
    authenticate without a secret in the URL.
    """
    for path in (
        f"/api/downloads/{job_id}",
        f"/api/ws/downloads/{job_id}",
    ):
        response.set_cookie(
            key=JOB_COOKIE_NAME,
            value=capability,
            path=path,
            httponly=True,
            secure=secure,
            samesite="strict",
        )


@router.post("/downloads", response_model=DownloadJobSnapshot, status_code=202)
async def create_download(
    payload: DownloadRequest,
    request: Request,
    response: Response,
) -> DownloadJobSnapshot:
    """Validate the request and schedule a single-video download job."""
    settings = request.app.state.settings
    client_key = resolve_client_key(
        request.scope,
        settings.trusted_proxy_ips,
        settings.client_ipv6_prefix_length,
    )
    snapshot, capability = await _manager(request).create_job(
        payload,
        client_key=client_key,
    )
    response.headers["Location"] = f"/api/downloads/{snapshot.job_id}"
    response.headers["Cache-Control"] = "private, no-store"
    # Non-browser clients need one retrievable copy of the secret; browsers use
    # the HttpOnly cookies and never need to read this header.
    response.headers["X-TubeMax-Capability"] = capability
    _set_job_capability_cookies(
        response,
        job_id=snapshot.job_id,
        capability=capability,
        secure=settings.capability_cookie_secure,
    )
    return snapshot


@router.get("/downloads/{job_id}", response_model=DownloadJobSnapshot)
async def get_download(job_id: str, request: Request) -> DownloadJobSnapshot:
    """Return the authoritative snapshot, including after a reconnect."""
    capability = _presented_capability(request.headers, request.cookies)
    return _manager(request).get(job_id, capability)


@router.delete("/downloads/{job_id}", response_model=DownloadJobSnapshot)
async def cancel_download(job_id: str, request: Request) -> DownloadJobSnapshot:
    """Cancel a job and terminate its media subprocess."""
    capability = _presented_capability(request.headers, request.cookies)
    return await _manager(request).cancel(job_id, capability)


@router.get("/downloads/{job_id}/files/{file_id}")
async def get_download_file(job_id: str, file_id: str, request: Request) -> FileResponse:
    """Serve one completed file through an opaque, validated file id."""
    manager = _manager(request)
    settings = request.app.state.settings
    capability = _presented_capability(request.headers, request.cookies)
    stored = manager.file_for(job_id, file_id, capability)
    client_key = resolve_client_key(
        request.scope,
        settings.trusted_proxy_ips,
        settings.client_ipv6_prefix_length,
    )
    release = _begin_delivery(
        manager,
        job_id=job_id,
        capability=capability,
        client_key=client_key,
    )
    try:
        return LeasedFileResponse(
            stored.path,
            media_type=stored.content_type,
            filename=stored.display_name,
            headers={"Cache-Control": "private, no-store"},
            release=release,
        )
    except BaseException:
        release()
        raise


@router.get("/downloads/{job_id}/archive")
async def get_playlist_archive(job_id: str, request: Request) -> FileResponse:
    """Create and stream an on-demand archive of successful playlist files."""
    manager = _manager(request)
    settings = request.app.state.settings
    capability = _presented_capability(request.headers, request.cookies)
    archive = await manager.archive_for(job_id, capability)
    client_key = resolve_client_key(
        request.scope,
        settings.trusted_proxy_ips,
        settings.client_ipv6_prefix_length,
    )
    release = _begin_delivery(
        manager,
        job_id=job_id,
        capability=capability,
        client_key=client_key,
    )
    try:
        return LeasedFileResponse(
            archive.path,
            media_type=archive.content_type,
            filename=archive.display_name,
            headers={
                "Cache-Control": "private, no-store",
                "X-TubeMax-Archive-Files": str(archive.included_count),
                "X-TubeMax-Archive-Skipped": str(archive.skipped_count),
                "X-TubeMax-Archive-Partial": "true" if archive.partial else "false",
            },
            release=release,
        )
    except BaseException:
        release()
        raise


async def _close_socket(websocket: WebSocket, code: int, reason: str = "") -> None:
    with contextlib.suppress(Exception):
        async with asyncio.timeout(1.0):
            await websocket.close(code=code, reason=reason)


async def _send_socket(
    websocket: WebSocket,
    payload: dict,
    settings,
) -> bool:
    """Send one frame, returning False if the peer is gone or too slow."""
    try:
        async with asyncio.timeout(settings.websocket_send_timeout_seconds):
            await websocket.send_json(payload)
        return True
    except (TimeoutError, WebSocketDisconnect, RuntimeError):
        return False


async def _stream_download_events(
    websocket: WebSocket,
    queue: asyncio.Queue[dict],
    settings,
) -> None:
    """Send snapshots, heartbeat pings, and enforce an idle/liveness timeout."""
    loop = asyncio.get_running_loop()
    first = True
    last_client_activity = loop.time()
    next_heartbeat = last_client_activity + settings.websocket_heartbeat_seconds
    pong_limiter = ControlFrameRateLimiter(
        burst=settings.websocket_control_burst,
        refill_seconds=settings.websocket_heartbeat_seconds,
        now=last_client_activity,
    )

    event_task = asyncio.create_task(queue.get())
    receive_task = asyncio.create_task(websocket.receive())
    try:
        while True:
            now = loop.time()
            timeout = max(
                0.0,
                min(
                    settings.websocket_idle_timeout_seconds
                    - (now - last_client_activity),
                    next_heartbeat - now,
                ),
            )
            done, _ = await asyncio.wait(
                {event_task, receive_task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            now = loop.time()

            if event_task in done:
                snapshot = event_task.result()
                status = snapshot.get("status")
                terminal = status in {"completed", "failed", "cancelled"}
                event_type = "snapshot" if first else ("state" if terminal else "progress")
                first = False
                if not await _send_socket(
                    websocket,
                    {"type": event_type, "job": snapshot},
                    settings,
                ):
                    return
                if terminal:
                    return
                event_task = asyncio.create_task(queue.get())

            if receive_task in done:
                message = receive_task.result()
                if message.get("type") == "websocket.disconnect":
                    return
                if message.get("type") != "websocket.receive":
                    return
                text = message.get("text")
                binary = message.get("bytes")
                size = len(binary) if isinstance(binary, bytes) else len((text or "").encode())
                if size > settings.websocket_max_message_bytes:
                    await _close_socket(websocket, 1009, "message_too_large")
                    return
                if not isinstance(text, str):
                    await _close_socket(websocket, 1008, "receive_only")
                    return
                try:
                    payload = json.loads(text)
                except (TypeError, ValueError):
                    await _close_socket(websocket, 1008, "invalid_control_message")
                    return
                if payload != {"type": "pong"}:
                    await _close_socket(websocket, 1008, "receive_only")
                    return
                if not pong_limiter.allow(now):
                    await _close_socket(websocket, 1008, "control_rate_limited")
                    return
                last_client_activity = now
                receive_task = asyncio.create_task(websocket.receive())

            if now - last_client_activity >= settings.websocket_idle_timeout_seconds:
                await _close_socket(websocket, 1001, "idle_timeout")
                return

            if now >= next_heartbeat:
                if not await _send_socket(websocket, {"type": "heartbeat"}, settings):
                    return
                next_heartbeat = now + settings.websocket_heartbeat_seconds
    finally:
        event_task.cancel()
        receive_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await event_task
        with contextlib.suppress(asyncio.CancelledError):
            await receive_task


@router.websocket("/ws/downloads/{job_id}")
async def download_events(websocket: WebSocket, job_id: str) -> None:
    """Stream full snapshots to an authenticated same-origin browser."""
    settings = websocket.app.state.settings
    manager: DownloadManager = websocket.app.state.downloads
    registry: WebSocketConnectionRegistry = websocket.app.state.websocket_registry

    if not origin_allowed(
        websocket.headers.get("origin"),
        settings.websocket_allowed_origins,
    ):
        await _close_socket(websocket, _WS_ORIGIN_DENIED, "origin_not_allowed")
        return

    capability = _presented_capability(websocket.headers, websocket.cookies)
    try:
        manager.authorize(job_id, capability)
    except AppError:
        await _close_socket(websocket, _WS_UNAUTHORIZED, "job_not_found")
        return

    client_key = resolve_client_key(
        websocket.scope,
        settings.trusted_proxy_ips,
        settings.client_ipv6_prefix_length,
    )
    try:
        lease = registry.acquire(client_key, job_id)
    except WebSocketConnectionLimitError:
        await _close_socket(websocket, _WS_LIMIT_REACHED, "connection_limit")
        return

    queue: asyncio.Queue[dict] | None = None
    accepted = False
    try:
        queue = manager.subscribe(job_id, capability)
        await websocket.accept()
        accepted = True
        registry.register(websocket)
        await _stream_download_events(websocket, queue, settings)
    except AppError as exc:
        if accepted:
            await _send_socket(
                websocket,
                {"type": "error", "error": {"code": exc.code, "message": exc.message}},
                settings,
            )
        await _close_socket(websocket, _WS_UNAUTHORIZED, "job_not_found")
    except (WebSocketDisconnect, RuntimeError):
        return
    finally:
        if queue is not None:
            manager.unsubscribe(job_id, queue)
        registry.unregister(websocket)
        registry.release(lease)
        if accepted:
            await _close_socket(websocket, 1000)
