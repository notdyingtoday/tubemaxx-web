"""Trustworthy client identity and bounded per-client request windows.

Proxy headers are never trusted just because they are present. They are used
only when the direct socket peer is one of the configured trusted proxies.
Nginx must overwrite ``X-Real-IP`` and ``X-Forwarded-For`` rather than append
to client-supplied values, and Uvicorn must run with ``--no-proxy-headers``.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import ip_address, ip_network
from typing import Any

from starlette.datastructures import Headers

from app.config import Settings
from app.core.errors import AppError
from app.core.observability import RejectionLogger
from app.core.timing import current_analysis_timing_id

logger = logging.getLogger(__name__)


def _normalize_ip(value: str) -> str | None:
    text = value.strip().strip("[]")
    if not text:
        return None
    try:
        parsed = ip_address(text)
    except ValueError:
        return None
    if parsed.version == 6 and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    return parsed.compressed


def _host_key(value: str) -> str:
    """Normalize an IP or preserve a non-IP test peer name."""
    return _normalize_ip(value) or value.strip().lower()


def _trusted_keys(values: list[str]) -> set[str]:
    trusted: set[str] = set()
    for value in values:
        normalized = _normalize_ip(value)
        trusted.add(normalized if normalized is not None else value.strip().lower())
    return trusted


def resolve_client_ip(scope: dict[str, Any], trusted_proxy_ips: list[str]) -> str:
    """Return the client address, honoring forwarded headers only from peers.

    ``scope["client"]`` is the socket peer. With Uvicorn's proxy-header
    processing disabled it cannot be rewritten by a request header.
    """
    peer = "unknown"
    client = scope.get("client")
    if isinstance(client, (tuple, list)) and client:
        peer = _host_key(str(client[0]))

    trusted = _trusted_keys(trusted_proxy_ips)
    if peer not in trusted:
        return peer

    headers = Headers(scope=scope)
    real_ip = headers.get("x-real-ip")
    if real_ip:
        normalized = _normalize_ip(real_ip)
        if normalized is not None:
            return normalized

    forwarded = headers.get("x-forwarded-for")
    if forwarded:
        candidates = [_normalize_ip(part) for part in forwarded.split(",")]
        valid = [candidate for candidate in candidates if candidate is not None]
        # Rightmost non-proxy address is the one appended by our trusted edge.
        for candidate in reversed(valid):
            if candidate not in trusted:
                return candidate
        if valid:
            return valid[0]

    return peer


def client_limit_key(value: str, ipv6_prefix_length: int) -> str:
    """Return a namespaced, aggregated key for quota accounting.

    IPv4 remains exact. IPv6 is aggregated to the configured prefix so an
    attacker cannot rotate addresses within a /64 to evade limits. This must
    only be called with an address already resolved by ``resolve_client_ip``;
    it never reads forwarding headers itself.
    """
    text = (value or "").strip()
    try:
        parsed = ip_address(text)
    except ValueError:
        return f"name:{text.lower() or 'unknown'}"
    if parsed.version == 6 and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    if parsed.version == 6:
        network = ip_network(
            f"{parsed.compressed}/{ipv6_prefix_length}",
            strict=False,
        )
        return f"v6:{network.with_prefixlen}"
    return f"v4:{parsed.compressed}"


def resolve_client_key(
    scope: dict[str, Any],
    trusted_proxy_ips: list[str],
    ipv6_prefix_length: int,
) -> str:
    """Resolve a trusted client address, then aggregate it for quotas."""
    return client_limit_key(
        resolve_client_ip(scope, trusted_proxy_ips),
        ipv6_prefix_length,
    )


def retry_after_header(seconds: int) -> dict[str, str]:
    return {"Retry-After": str(max(1, seconds))}


class SlidingWindowLimiter:
    """A small in-memory per-key request counter.

    This is intentionally process-local, matching the single-worker job store.
    Expired entries are pruned and the key map has a hard maximum, so a stream
    of unique source addresses cannot grow the dictionary without limit.
    """

    def __init__(self, limit: int, window_seconds: float, *, max_keys: int = 10000) -> None:
        self._limit = limit
        self._window = window_seconds
        self._max_keys = max(1, max_keys)
        self._hits: dict[str, deque[float]] = {}

    def retry_after(self, key: str) -> int:
        """Record one request, or return seconds-to-wait when over the limit."""
        now = time.monotonic()
        cutoff = now - self._window
        hits = self._hits.get(key)
        if hits is None:
            if len(self._hits) >= self._max_keys:
                self._hits.pop(next(iter(self._hits)), None)
            hits = deque()
            self._hits[key] = hits

        while hits and hits[0] <= cutoff:
            hits.popleft()

        if len(hits) >= self._limit:
            return max(1, math.ceil(hits[0] + self._window - now))

        hits.append(now)
        self._prune(now)
        return 0

    def _prune(self, now: float) -> None:
        if len(self._hits) <= self._max_keys:
            return
        cutoff = now - self._window
        for key, hits in list(self._hits.items()):
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if not hits:
                self._hits.pop(key, None)
            if len(self._hits) <= self._max_keys:
                return
        # Every remaining key has unexpired hits. A stream of unique keys must
        # still not grow memory without a hard bound.
        while len(self._hits) > self._max_keys:
            self._hits.pop(next(iter(self._hits)), None)


class AnalysisGate:
    """Bound analysis work globally, per client, and per waiter budget."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._semaphore = asyncio.Semaphore(settings.analysis_max_concurrency)
        self._client_limits = SlidingWindowLimiter(
            settings.client_analysis_requests,
            settings.client_rate_window_seconds,
            max_keys=settings.client_max_tracked_keys,
        )
        self._client_daily_limits = SlidingWindowLimiter(
            settings.analysis_max_requests_per_client_per_day,
            86400.0,
            max_keys=settings.client_max_tracked_keys,
        )
        self._global_limits = SlidingWindowLimiter(
            settings.analysis_global_requests,
            settings.client_rate_window_seconds,
            max_keys=1,
        )
        self._active_by_client: dict[str, int] = {}
        self._waiters = 0
        self._rejections = RejectionLogger()

    def check_client(self, client_key: str) -> None:
        retry = self._client_limits.retry_after(client_key)
        if retry:
            self._reject_rate(
                "client_rate",
                self._settings.client_analysis_requests,
                retry,
            )
        retry = self._client_daily_limits.retry_after(client_key)
        if retry:
            self._reject_rate(
                "client_daily",
                self._settings.analysis_max_requests_per_client_per_day,
                retry,
            )
        retry = self._global_limits.retry_after("__global__")
        if retry:
            self._reject_rate(
                "global_rate",
                self._settings.analysis_global_requests,
                retry,
            )

    @asynccontextmanager
    async def slot(self, client_key: str) -> AsyncIterator[None]:
        gate_started = time.perf_counter()
        waiting = self._semaphore.locked()
        if waiting and self._waiters >= self._settings.analysis_max_waiters:
            self._reject_busy("waiter_limit", self._settings.analysis_max_waiters)
        active = self._active_by_client.get(client_key, 0)
        if active >= self._settings.analysis_max_concurrent_per_client:
            self._reject_busy(
                "client_concurrency",
                self._settings.analysis_max_concurrent_per_client,
            )

        if waiting:
            self._waiters += 1
        self._active_by_client[client_key] = active + 1
        acquired = False
        try:
            try:
                async with asyncio.timeout(
                    self._settings.analysis_queue_timeout_seconds
                ):
                    await self._semaphore.acquire()
                acquired = True
            except TimeoutError as exc:
                self._rejections.log(
                    logger,
                    scope="analysis",
                    reason="queue_timeout",
                    limit=self._settings.analysis_max_concurrency,
                    retry_after=self._settings.retry_after_seconds,
                )
                raise AppError(
                    "analysis_busy",
                    "The analysis service is busy. Try again shortly.",
                    429,
                    retry_after_header(self._settings.retry_after_seconds),
                ) from exc

            logger.info(
                "analysis.gate id=%s wait_ms=%.2f waiting=%s active_by_client=%s",
                current_analysis_timing_id(),
                (time.perf_counter() - gate_started) * 1000.0,
                waiting,
                active,
            )
            yield
        finally:
            if acquired:
                self._semaphore.release()
            if waiting:
                self._waiters = max(0, self._waiters - 1)
            remaining = self._active_by_client.get(client_key, 0) - 1
            if remaining > 0:
                self._active_by_client[client_key] = remaining
            else:
                self._active_by_client.pop(client_key, None)

    def _reject_rate(self, reason: str, limit: int, retry: int) -> None:
        self._rejections.log(
            logger,
            scope="analysis",
            reason=reason,
            limit=limit,
            retry_after=retry,
        )
        raise AppError(
            "rate_limited",
            "Too many analysis requests. Try again shortly.",
            429,
            retry_after_header(retry),
        )

    def _reject_busy(self, reason: str, limit: int) -> None:
        retry = self._settings.retry_after_seconds
        self._rejections.log(
            logger,
            scope="analysis",
            reason=reason,
            limit=limit,
            retry_after=retry,
        )
        raise AppError(
            "analysis_busy",
            "The analysis service is busy. Try again shortly.",
            429,
            retry_after_header(retry),
        )
