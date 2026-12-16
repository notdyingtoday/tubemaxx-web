"""ASGI request-body limiting with an early 413 response."""

from __future__ import annotations

import json
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_TOO_LARGE_BODY = {
    "error": {
        "code": "request_too_large",
        "message": "The request body is too large.",
    }
}


class RequestBodyLimitMiddleware:
    """Reject oversized HTTP bodies without letting the app buffer them.

    At most ``max_body_bytes`` are held while reading. A larger body is rejected
    as soon as the limit is crossed, so an attacker cannot force the application
    to parse an arbitrarily large JSON document.
    """

    def __init__(self, app: ASGIApp, *, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        declared = headers.get("content-length")
        if declared is not None:
            try:
                if int(declared) > self.max_body_bytes:
                    await self._reject(send)
                    return
            except ValueError:
                # A malformed length is handled by the streaming counter.
                pass

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.max_body_bytes:
                await self._reject(send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {
                    "type": "http.request",
                    "body": bytes(body),
                    "more_body": False,
                }
            return await receive()

        await self.app(scope, replay, send)

    @staticmethod
    async def _reject(send: Send) -> None:
        body = json.dumps(_TOO_LARGE_BODY, separators=(",", ":")).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class ProtectedDownloadCacheMiddleware:
    """Apply a private, non-storable policy to every download API response.

    This covers successful snapshots, mutation responses, file/archive streams,
    authorization errors, validation errors, and unexpected errors. Capabilities
    are credentials, so no shared or browser cache should retain a response for
    these paths.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path != "/api/downloads" and not path.startswith("/api/downloads/"):
            await self.app(scope, receive, send)
            return

        async def send_with_policy(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "private, no-store"
                headers["Pragma"] = "no-cache"
                vary = headers.get("Vary")
                if vary:
                    values = [value.strip() for value in vary.split(",") if value.strip()]
                    lowered = {value.lower() for value in values}
                    for required in ("Cookie", "Authorization"):
                        if required.lower() not in lowered:
                            values.append(required)
                    headers["Vary"] = ", ".join(values)
                else:
                    headers["Vary"] = "Cookie, Authorization"
            await send(message)

        await self.app(scope, receive, send_with_policy)


def client_scope_ip(scope: dict[str, Any]) -> str:
    """Small compatibility helper used by tests and diagnostics."""
    client = scope.get("client")
    if isinstance(client, (tuple, list)) and client:
        return str(client[0])
    return "unknown"
