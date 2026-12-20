"""Redacted JSONL and compact log formatters with rotating dual-sink scopes."""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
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


def _resolve_str_field(*candidates: object, max_length: int) -> str | None:
    for candidate in candidates:
        cleaned = _opt_str(candidate, max_length=max_length)
        if cleaned is not None:
            return cleaned
    return None


@dataclass(frozen=True, slots=True)
class _ResolvedLogFields:
    service: str | None
    task_id: str | None
    dispatch_id: str | None
    phase: str | None
    round_value: int | None
    runtime: str | None
    correlation_id: str | None
    error_type: str | None
    returncode: int | None
    duration_ms: int | float | None


def _resolve_common_fields(
    record: logging.LogRecord,
    *,
    default_service: str | None,
) -> _ResolvedLogFields:
    ctx = get_log_context()
    extra = record.__dict__
    round_value = _opt_int(extra.get("round"))
    if round_value is None:
        round_value = _opt_int(ctx.round)
    return _ResolvedLogFields(
        service=_resolve_str_field(
            extra.get("service"), ctx.service, default_service, max_length=64
        ),
        task_id=_resolve_str_field(extra.get("task_id"), ctx.task_id, max_length=128),
        dispatch_id=_resolve_str_field(
            extra.get("dispatch_id"), ctx.dispatch_id, max_length=128
        ),
        phase=_resolve_str_field(extra.get("phase"), ctx.phase, max_length=64),
        round_value=round_value,
        runtime=_resolve_str_field(extra.get("runtime"), ctx.runtime, max_length=64),
        correlation_id=_resolve_correlation_id(record),
        error_type=_resolve_error_type(record),
        returncode=_opt_int(extra.get("returncode")),
        duration_ms=_opt_number(extra.get("duration_ms")),
    )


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
        extra = record.__dict__
        fields = _resolve_common_fields(record, default_service=self._service)

        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": _LEVELS.get(record.levelno, "UNKNOWN"),
            "service": fields.service,
            "logger": sanitize_log_text(record.name, max_length=200),
            "event": _opt_str(extra.get("event"), max_length=128),
            "correlation_id": fields.correlation_id,
            "task_id": fields.task_id,
            "dispatch_id": fields.dispatch_id,
            "phase": fields.phase,
            "round": fields.round_value,
            "runtime": fields.runtime,
            "error_type": fields.error_type,
            "returncode": fields.returncode,
            "duration_ms": fields.duration_ms,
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
        fields = _resolve_common_fields(record, default_service=self._service)
        ts = datetime.fromtimestamp(record.created, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        level = _LEVELS.get(record.levelno, "UNKNOWN")

        tags: list[str] = []
        if fields.task_id:
            tags.append(f"task={fields.task_id}")
        if fields.dispatch_id:
            tags.append(f"dispatch={fields.dispatch_id}")
        if fields.phase:
            tags.append(f"phase={fields.phase}")
        if fields.round_value is not None:
            tags.append(f"round={fields.round_value}")
        if fields.correlation_id:
            tags.append(f"corr={fields.correlation_id}")

        parts = [ts, level]
        if fields.service:
            parts.append(f"[{fields.service}]")
        if tags:
            parts.append(f"[{' '.join(tags)}]")
        parts.append(_safe_message(record, max_length=self._max_message_length))

        suffix: list[str] = []
        if fields.error_type:
            suffix.append(f"error_type={fields.error_type}")
        if fields.returncode is not None:
            suffix.append(f"returncode={fields.returncode}")
        if fields.duration_ms is not None:
            suffix.append(f"duration_ms={fields.duration_ms}")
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


def _emit_file_fallback_notice(
    stderr_handler: logging.Handler,
    *,
    message: str,
    error_type: str,
) -> None:
    safe_error = sanitize_log_text(error_type, max_length=128) or "OSError"
    warning_record = logging.LogRecord(
        name="agent_workflow.observability.structured_logging",
        level=logging.WARNING,
        pathname=__file__,
        lineno=0,
        msg=message,
        args=(safe_error,),
        exc_info=None,
    )
    warning_record.event = "log_file_fallback"
    warning_record.error_type = safe_error
    try:
        stderr_handler.emit(warning_record)
    except Exception:
        pass


class _SafeRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler that disables itself and never prints raw records on error."""

    def __init__(
        self,
        filename: str | Path,
        *,
        max_bytes: int,
        backup_count: int,
        fallback_handler: logging.Handler,
    ) -> None:
        super().__init__(
            filename,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        self._fallback_handler = fallback_handler
        self._disabled = False

    def emit(self, record: logging.LogRecord) -> None:
        if self._disabled:
            return
        super().emit(record)

    def handleError(self, record: logging.LogRecord) -> None:
        if self._disabled:
            return
        self._disabled = True
        exc_type = sys.exc_info()[0]
        error_name = exc_type.__name__ if exc_type is not None else "OSError"
        try:
            self.close()
        except Exception:
            pass
        _emit_file_fallback_notice(
            self._fallback_handler,
            message="Rotating JSONL log file failed (%s); disabled file sink and falling back to stderr",
            error_type=error_name,
        )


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
            file_handler = _SafeRotatingFileHandler(
                log_path,
                max_bytes=max_bytes,
                backup_count=backup_count,
                fallback_handler=stderr_handler,
            )
            file_handler.setFormatter(JsonlFormatter(service=service))
            handlers.append(file_handler)
        except OSError as exc:
            _emit_file_fallback_notice(
                stderr_handler,
                message="Failed to open rotating JSONL log file (%s); falling back to stderr",
                error_type=type(exc).__name__,
            )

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
