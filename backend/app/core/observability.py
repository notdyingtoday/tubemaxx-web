"""Small, privacy-preserving helpers for abuse-limit observability."""

from __future__ import annotations

import logging
import time


class RejectionLogger:
    """Rate-limit repeated admission rejection log lines per scope/reason.

    The log line deliberately contains no client address, prefix, request URL,
    capability, or other request data. It is intended for aggregate operational
    monitoring of pressure on the service.
    """

    def __init__(self, interval_seconds: float = 30.0) -> None:
        self._interval = max(1.0, interval_seconds)
        self._last_logged: dict[tuple[str, str], float] = {}

    def log(
        self,
        logger: logging.Logger,
        *,
        scope: str,
        reason: str,
        limit: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        now = time.monotonic()
        key = (scope, reason)
        last = self._last_logged.get(key)
        if last is not None and now - last < self._interval:
            return
        self._last_logged[key] = now
        logger.info(
            "abuse_limit_rejected scope=%s reason=%s limit=%s retry_after=%s",
            scope,
            reason,
            limit if limit is not None else "-",
            retry_after if retry_after is not None else "-",
        )
