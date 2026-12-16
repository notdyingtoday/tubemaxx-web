"""Origin validation and bounded WebSocket connection accounting."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize_origin(value: str | None) -> str | None:
    """Return a canonical ``scheme://host[:port]`` origin, or ``None``.

    Only an absolute HTTP(S) origin is accepted. Paths other than ``/``,
    queries, fragments, userinfo, wildcards, and opaque origins are rejected so
    an allowlist entry cannot accidentally act as a pattern.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text.lower() == "null" or "*" in text:
        return None
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        return None
    if not parts.hostname or parts.username is not None or parts.password is not None:
        return None
    if port is not None and not 1 <= port <= 65535:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    if port == _DEFAULT_PORTS[scheme]:
        port = None
    host = parts.hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{scheme}://{host}" if port is None else f"{scheme}://{host}:{port}"


def origin_allowed(origin: str | None, allowed_origins: list[str]) -> bool:
    """Return whether ``origin`` exactly matches one configured origin."""
    candidate = normalize_origin(origin)
    if candidate is None:
        return False
    return any(
        normalized == candidate
        for normalized in (normalize_origin(item) for item in allowed_origins)
    )


class ControlFrameRateLimiter:
    """Small token bucket for client-originated WebSocket control frames.

    Heartbeats are intentionally infrequent, so a burst of a few pongs is
    harmless. The bucket refills at one token per heartbeat interval; a client
    that sends pongs faster than the heartbeat cadence is closed as a policy
    violation instead of monopolizing the event loop.
    """

    def __init__(self, *, burst: int, refill_seconds: float, now: float) -> None:
        if burst < 1:
            raise ValueError("burst must be positive")
        if refill_seconds <= 0:
            raise ValueError("refill_seconds must be positive")
        self._capacity = float(burst)
        self._tokens = float(burst)
        self._refill_seconds = float(refill_seconds)
        self._updated_at = now

    @property
    def tokens(self) -> float:
        return self._tokens

    def allow(self, now: float) -> bool:
        """Consume one token, refilling at the configured heartbeat cadence."""
        elapsed = max(0.0, now - self._updated_at)
        self._tokens = min(
            self._capacity,
            self._tokens + elapsed / self._refill_seconds,
        )
        self._updated_at = now
        if self._tokens < 1.0:
            return False
        self._tokens -= 1.0
        return True


@dataclass(frozen=True)
class WebSocketLease:
    client_key: str
    job_id: str


class WebSocketConnectionLimitError(Exception):
    """Raised before acceptance when a configured connection cap is reached."""

    def __init__(self, scope: str) -> None:
        super().__init__(scope)
        self.scope = scope


class WebSocketConnectionRegistry:
    """Track active browser sockets with global, client, and job caps.

    All methods are called from the application's single event loop. Counts are
    acquired before the handshake is accepted and released in the route's
    ``finally`` block, including timeout, disconnect, and error paths.
    """

    def __init__(
        self,
        *,
        max_connections: int,
        max_connections_per_client: int,
        max_connections_per_job: int,
    ) -> None:
        if max_connections < 1:
            raise ValueError("max_connections must be positive")
        if not 1 <= max_connections_per_client <= max_connections:
            raise ValueError("per-client cap must not exceed the global cap")
        if not 1 <= max_connections_per_job <= max_connections:
            raise ValueError("per-job cap must not exceed the global cap")
        self._max_connections = max_connections
        self._max_per_client = max_connections_per_client
        self._max_per_job = max_connections_per_job
        self._active = 0
        self._by_client: dict[str, int] = {}
        self._by_job: dict[str, int] = {}
        self._sockets: set[Any] = set()

    @property
    def active(self) -> int:
        return self._active

    def client_count(self, client_key: str) -> int:
        return self._by_client.get(client_key, 0)

    def job_count(self, job_id: str) -> int:
        return self._by_job.get(job_id, 0)

    def acquire(self, client_key: str, job_id: str) -> WebSocketLease:
        if self._active >= self._max_connections:
            raise WebSocketConnectionLimitError("global")
        if self._by_client.get(client_key, 0) >= self._max_per_client:
            raise WebSocketConnectionLimitError("client")
        if self._by_job.get(job_id, 0) >= self._max_per_job:
            raise WebSocketConnectionLimitError("job")
        self._active += 1
        self._by_client[client_key] = self._by_client.get(client_key, 0) + 1
        self._by_job[job_id] = self._by_job.get(job_id, 0) + 1
        return WebSocketLease(client_key=client_key, job_id=job_id)

    def release(self, lease: WebSocketLease) -> None:
        self._active = max(0, self._active - 1)
        for counts, key in (
            (self._by_client, lease.client_key),
            (self._by_job, lease.job_id),
        ):
            remaining = counts.get(key, 0) - 1
            if remaining > 0:
                counts[key] = remaining
            else:
                counts.pop(key, None)

    def register(self, websocket: Any) -> None:
        self._sockets.add(websocket)

    def unregister(self, websocket: Any) -> None:
        self._sockets.discard(websocket)

    async def shutdown(self) -> None:
        """Close accepted sockets concurrently and clear accounting.

        The previous sequential implementation could spend up to one second per
        socket, which can exceed the systemd stop timeout when the connection
        cap is full. Concurrent close attempts keep the shutdown cost bounded by
        one socket timeout rather than the number of sockets.
        """
        sockets = list(self._sockets)
        self._sockets.clear()
        if sockets:
            await asyncio.gather(
                *(self._close_for_shutdown(websocket) for websocket in sockets),
                return_exceptions=True,
            )
        self._active = 0
        self._by_client.clear()
        self._by_job.clear()

    @staticmethod
    async def _close_for_shutdown(websocket: Any) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(websocket.close(code=1001), timeout=1.0)
