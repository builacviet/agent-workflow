"""Request- and task-scoped logging context using ContextVar."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LogContext:
    """Immutable snapshot of structured logging context fields."""

    service: str | None = None
    task_id: str | None = None
    dispatch_id: str | None = None
    phase: str | None = None
    round: int | None = None
    runtime: str | None = None


_UNSET = object()
_EMPTY_CONTEXT = LogContext()
_log_context: ContextVar[LogContext] = ContextVar("log_context", default=_EMPTY_CONTEXT)


def _normalize_str_field(value: object, current: str | None) -> str | None:
    if value is _UNSET:
        return current
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped else None
    raise TypeError(
        f"Expected str or None for log context field, got {type(value).__name__}"
    )


def _normalize_round_field(value: object, current: int | None) -> int | None:
    if value is _UNSET:
        return current
    if value is None:
        return None
    if type(value) is int:
        return value
    raise TypeError(f"Expected int or None for round, got {type(value).__name__}")


def get_log_context() -> LogContext:
    """Return the active structured logging context for the current execution scope."""
    return _log_context.get()


def set_log_context(context: LogContext) -> Token[LogContext]:
    """Set the current logging context and return its restoration token."""
    if not isinstance(context, LogContext):
        raise TypeError("context must be a LogContext instance")
    return _log_context.set(context)


@contextmanager
def log_context(
    service: str | None | object = _UNSET,
    task_id: str | None | object = _UNSET,
    dispatch_id: str | None | object = _UNSET,
    phase: str | None | object = _UNSET,
    round: int | None | object = _UNSET,
    runtime: str | None | object = _UNSET,
) -> Iterator[LogContext]:
    """Bind logging context fields for the current scope and restore on exit."""
    current = _log_context.get()
    updated = LogContext(
        service=_normalize_str_field(service, current.service),
        task_id=_normalize_str_field(task_id, current.task_id),
        dispatch_id=_normalize_str_field(dispatch_id, current.dispatch_id),
        phase=_normalize_str_field(phase, current.phase),
        round=_normalize_round_field(round, current.round),
        runtime=_normalize_str_field(runtime, current.runtime),
    )
    token = _log_context.set(updated)
    try:
        yield updated
    finally:
        _log_context.reset(token)
