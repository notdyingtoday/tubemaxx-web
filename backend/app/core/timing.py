"""Request-scoped correlation id for analysis timing logs.

This module is instrumentation-only. It lets the HTTP middleware, endpoint,
and services emit one consistent id so concurrent analyses can be separated
when reading the logs.
"""

from __future__ import annotations

import contextvars

_analysis_timing_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "analysis_timing_id", default="-"
)


def current_analysis_timing_id() -> str:
    """Return the current analysis correlation id, or ``-`` outside a request."""
    return _analysis_timing_id.get()


def set_analysis_timing_id(value: str) -> contextvars.Token[str]:
    """Bind an analysis correlation id to the current context."""
    return _analysis_timing_id.set(value)


def reset_analysis_timing_id(token: contextvars.Token[str]) -> None:
    """Restore the previous correlation id."""
    _analysis_timing_id.reset(token)
