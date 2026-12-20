"""Redacted JSONL and compact log formatters with rotating dual-sink scopes."""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TextIO

from agent_workflow.observability.correlation import (
    get_correlation_id,
    is_valid_correlation_id,
)
from agent_workflow.observability.log_context import get_log_context
from agent_workflow.observability.redaction import (
    DEFAULT_MAX_LOG_LENGTH,
    sanitize_log_text,
)

CONTROLLER_LOG_MAX_BYTES = 10 * 1024 * 1024
CONTROLLER_LOG_BACKUP_COUNT = 5
DEFAULT_STDERR_TAIL_LENGTH = 500

JSONL_SCHEMA_FIELDS: tuple[str, ...] = (
    "ts",
    "level",
    "service",
    "logger",
    "event",
    "correlation_id",
    "task_id",
    "dispatch_id",
    "phase",
    "round",
    "runtime",
    "error_type",
    "returncode",
    "duration_ms",
    "message",
    "stderr_tail",
)

_LEVELS: dict[int, str] = {
    logging.DEBUG: "DEBUG",
    logging.INFO: "INFO",
    logging.WARNING: "WARNING",
    logging.ERROR: "ERROR",
    logging.CRITICAL: "CRITICAL",
}


def _safe_message(record: logging.LogRecord, *, max_length: int) -> str:
    try:
        raw = record.getMessage()
    except (TypeError, ValueError):
        raw = str(record.msg)
    return sanitize_log_text(raw, max_length=max_length)


def _opt_str(value: object, *, max_length: int = 128) -> str | None:
    if isinstance(value, str):
        cleaned = sanitize_log_text(value, max_length=max_length)
        return cleaned if cleaned else None
    return None


def _opt_int(value: object) -> int | None:
    return value if type(value) is int else None


def _opt_number(value: object) -> int | float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def _resolve_error_type(record: logging.LogRecord) -> str | None:
    explicit = _opt_str(record.__dict__.get("error_type"), max_length=128)
    if explicit is not None:
        return explicit
    if record.exc_info and record.exc_info[0] is not None:
        return sanitize_log_text(record.exc_info[0].__name__, max_length=128) or None
    return None


def _resolve_correlation_id(record: logging.LogRecord) -> str | None:
    explicit = record.__dict__.get("correlation_id")
    if is_valid_correlation_id(explicit):
        return explicit
    current = get_correlation_id()
    return current if is_valid_correlation_id(current) else None


class JsonlFormatter(logging.Formatter):
    """Format log records as single-line redacted JSONL compatible with Grafana Loki."""

    def __init__(
        self,
        *,
        service: str | None = None,
        max_message_length: int = DEFAULT_MAX_LOG_LENGTH,
        max_stderr_length: int = DEFAULT_STDERR_TAIL_LENGTH,
    ) -> None:
        super().__init__()
        self._service = _opt_str(service, max_length=64)
        self._max_message_length = max_message_length
        self._max_stderr_length = max_stderr_length

    def format(self, record: logging.LogRecord) -> str:
        ctx = get_log_context()
        extra = record.__dict__
        round_value = _opt_int(extra.get("round"))
        if round_value is None:
            round_value = ctx.round

        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": _LEVELS.get(record.levelno, "UNKNOWN"),
            "service": _opt_str(extra.get("service"), max_length=64)
            or ctx.service
            or self._service,
            "logger": sanitize_log_text(record.name, max_length=200),
            "event": _opt_str(extra.get("event"), max_length=128),
            "correlation_id": _resolve_correlation_id(record),
            "task_id": _opt_str(extra.get("task_id"), max_length=128) or ctx.task_id,
            "dispatch_id": _opt_str(extra.get("dispatch_id"), max_length=128)
            or ctx.dispatch_id,
            "phase": _opt_str(extra.get("phase"), max_length=64) or ctx.phase,
            "round": round_value,
            "runtime": _opt_str(extra.get("runtime"), max_length=64) or ctx.runtime,
            "error_type": _resolve_error_type(record),
            "returncode": _opt_int(extra.get("returncode")),
            "duration_ms": _opt_number(extra.get("duration_ms")),
            "message": _safe_message(record, max_length=self._max_message_length),
            "stderr_tail": _opt_str(
                extra.get("stderr_tail"), max_length=self._max_stderr_length
            ),
        }
        return json.dumps(payload, ensure_ascii=False)


class CompactFormatter(logging.Formatter):
    """Human-readable single-line terminal formatter with secret redaction."""

    def __init__(
        self,
        *,
        service: str | None = None,
        max_message_length: int = DEFAULT_MAX_LOG_LENGTH,
    ) -> None:
        super().__init__()
        self._service = _opt_str(service, max_length=64)
        self._max_message_length = max_message_length

    def format(self, record: logging.LogRecord) -> str:
        ctx = get_log_context()
        extra = record.__dict__
        ts = datetime.fromtimestamp(record.created, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        level = _LEVELS.get(record.levelno, "UNKNOWN")
        service = (
            _opt_str(extra.get("service"), max_length=64)
            or ctx.service
            or self._service
        )
        task_id = _opt_str(extra.get("task_id"), max_length=128) or ctx.task_id
        dispatch_id = (
            _opt_str(extra.get("dispatch_id"), max_length=128) or ctx.dispatch_id
        )
        phase = _opt_str(extra.get("phase"), max_length=64) or ctx.phase
        round_value = _opt_int(extra.get("round"))
        if round_value is None:
            round_value = ctx.round
        correlation_id = _resolve_correlation_id(record)
        error_type = _resolve_error_type(record)
        returncode = _opt_int(extra.get("returncode"))
        duration_ms = _opt_number(extra.get("duration_ms"))

        tags: list[str] = []
        if task_id:
            tags.append(f"task={task_id}")
        if dispatch_id:
            tags.append(f"dispatch={dispatch_id}")
        if phase:
            tags.append(f"phase={phase}")
        if round_value is not None:
            tags.append(f"round={round_value}")
        if correlation_id:
            tags.append(f"corr={correlation_id}")

        parts = [ts, level]
        if service:
            parts.append(f"[{service}]")
        if tags:
            parts.append(f"[{' '.join(tags)}]")
        parts.append(_safe_message(record, max_length=self._max_message_length))

        suffix: list[str] = []
        if error_type:
            suffix.append(f"error_type={error_type}")
        if returncode is not None:
            suffix.append(f"returncode={returncode}")
        if duration_ms is not None:
            suffix.append(f"duration_ms={duration_ms}")
        if suffix:
            parts.append(f"({' '.join(suffix)})")

        return " ".join(parts)


@contextmanager
def _attach_handlers(
    *,
    logger_names: tuple[str, ...],
    handlers: tuple[logging.Handler, ...],
    level: int,
) -> Iterator[None]:
    loggers = tuple(logging.getLogger(name) for name in logger_names)
    previous = [(logger, logger.level, logger.propagate) for logger in loggers]
    for logger in loggers:
        for handler in handlers:
            logger.addHandler(handler)
        logger.setLevel(level)
        logger.propagate = False
    try:
        yield
    finally:
        for logger, orig_level, orig_propagate in previous:
            for handler in handlers:
                logger.removeHandler(handler)
            logger.setLevel(orig_level)
            logger.propagate = orig_propagate
        for handler in handlers:
            handler.close()


@contextmanager
def dual_sink_log_scope(
    *,
    scratch_dir: str | Path | None,
    service: str = "controller",
    log_format: str | None = None,
    logger_names: tuple[str, ...] = ("agent_workflow",),
    level: int = logging.INFO,
    max_bytes: int = CONTROLLER_LOG_MAX_BYTES,
    backup_count: int = CONTROLLER_LOG_BACKUP_COUNT,
    stream: TextIO | None = None,
) -> Iterator[None]:
    """Attach terminal (compact/JSON) + rotating JSONL file sink with fail-safe fallback."""
    resolved_format = (
        log_format
        if log_format is not None
        else os.environ.get("WFC_LOG_FORMAT", "compact")
    )
    use_json_terminal = resolved_format.strip().lower() == "json"

    stderr_handler = logging.StreamHandler(stream or sys.stderr)
    stderr_handler.setFormatter(
        JsonlFormatter(service=service)
        if use_json_terminal
        else CompactFormatter(service=service)
    )
    handlers: list[logging.Handler] = [stderr_handler]

    if scratch_dir is not None and str(scratch_dir).strip():
        log_path = Path(scratch_dir) / "logs" / "controller.jsonl"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(
                log_path,
                maxBytes=max_bytes,
                backupCount=backup_count,
                encoding="utf-8",
            )
            file_handler.setFormatter(JsonlFormatter(service=service))
            handlers.append(file_handler)
        except OSError as exc:
            warning_record = logging.LogRecord(
                name="agent_workflow.observability.structured_logging",
                level=logging.WARNING,
                pathname=__file__,
                lineno=0,
                msg="Failed to open rotating JSONL log file (%s); falling back to stderr",
                args=(type(exc).__name__,),
                exc_info=None,
            )
            warning_record.event = "log_file_fallback"
            warning_record.error_type = type(exc).__name__
            stderr_handler.emit(warning_record)

    with _attach_handlers(
        logger_names=logger_names,
        handlers=tuple(handlers),
        level=level,
    ):
        yield


@contextmanager
def service_log_scope(
    *,
    service: str,
    logger_names: tuple[str, ...] = ("agent_workflow",),
    level: int = logging.INFO,
    stream: TextIO | None = None,
) -> Iterator[None]:
    """Attach a redacted JSONL stderr handler for long-running service processes."""
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonlFormatter(service=service))
    with _attach_handlers(
        logger_names=logger_names,
        handlers=(handler,),
        level=level,
    ):
        yield
