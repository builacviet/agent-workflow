"""Layer: Infrastructure
Responsibility: Redact subprocess/container stderr tails, emit structured container_failed logs, and write bounded failure artifacts.
Dependencies: Observability secret redaction and Python standard library logging/filesystem APIs.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from pathlib import Path

from agent_workflow.observability.redaction import (
    redact_secrets,
    sanitize_log_text,
)

DEFAULT_STDERR_TAIL_LENGTH = 1500
DEFAULT_EXCERPT_BYTES = 16 * 1024
DEFAULT_MAX_FAILURE_LOG_BYTES = 32 * 1024
DEFAULT_MAX_FAILURE_FILES = 50
DEFAULT_MAX_FAILURE_DIR_BYTES = 1024 * 1024

_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_ORPHAN_PEM_END_RE = re.compile(r"(?is)^.*?-----END [^-]*PRIVATE KEY-----")
_PREFIXED_KV_SECRET_RE = re.compile(
    r"(?i)(?P<key>\b[A-Za-z0-9_-]*(?:api[_-]?key|apikey|access[_-]?key|private[_-]?key|"
    r"client[_-]?secret|webhook[_-]?secret|signing[_-]?secret|token|secret|password|passwd|dsn))"
    r"\s*(?P<sep>[:=])\s*"
    r"(?!\[REDACTED\])"
    r"(?:\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'|[^\s,;}\]]+)"
)
_EXCERPT_SOURCE_CAP = 65536


def _decode_text(raw: bytes | str | None) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        return raw
    return ""


def _redact_bounded_source(raw: bytes | str | None) -> str:
    text = _decode_text(raw)
    if not text:
        return ""
    if len(text) > _EXCERPT_SOURCE_CAP:
        text = text[-_EXCERPT_SOURCE_CAP:]
    redacted = redact_secrets(text)
    redacted = _PREFIXED_KV_SECRET_RE.sub(r"\g<key>\g<sep>[REDACTED]", redacted)
    return _ORPHAN_PEM_END_RE.sub("[REDACTED_PEM]", redacted)


def redact_multiline_text(
    raw: bytes | str | None, *, max_bytes: int = DEFAULT_EXCERPT_BYTES
) -> str:
    """Redact secrets from multi-line diagnostic text and bound its UTF-8 byte length."""
    if max_bytes <= 0:
        return ""
    redacted = _redact_bounded_source(raw)
    if not redacted:
        return ""
    cleaned = redacted.replace("\x00", "")
    encoded = cleaned.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return cleaned
    marker = "...[truncated]\n"
    marker_bytes = marker.encode("utf-8")
    if max_bytes <= len(marker_bytes):
        return encoded[-max_bytes:].decode("utf-8", errors="ignore")
    tail = encoded[-(max_bytes - len(marker_bytes)) :].decode("utf-8", errors="ignore")
    return marker + tail


def sanitize_stderr_tail(
    raw: bytes | str | None,
    *,
    max_length: int = DEFAULT_STDERR_TAIL_LENGTH,
) -> str:
    """Redact secrets, collapse control chars to single-line, and keep bounded head+tail."""
    if max_length <= 0:
        return ""
    redacted = _redact_bounded_source(raw)
    if not redacted:
        return ""
    single_line = " ".join(redacted.split())
    if not single_line:
        return ""
    if len(single_line) <= max_length:
        return single_line
    marker = " ... "
    if max_length <= len(marker):
        return single_line[-max_length:]
    budget = max_length - len(marker)
    head_len = budget // 2
    tail_len = budget - head_len
    return f"{single_line[:head_len]}{marker}{single_line[-tail_len:]}"


def _safe_filename_segment(value: str | None, *, fallback: str) -> str:
    if not isinstance(value, str):
        return fallback
    cleaned = _FILENAME_SAFE_RE.sub("_", value.strip()).strip("._-")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned[:64]


def _prune_failure_artifacts(
    failures_dir: Path,
    *,
    max_files: int,
    max_dir_bytes: int,
) -> None:
    entries: list[tuple[int, str, int, Path]] = []
    for item in failures_dir.iterdir():
        if item.suffix != ".log" or item.is_symlink():
            continue
        try:
            info = item.lstat()
        except OSError:
            continue
        entries.append((info.st_mtime_ns, item.name, info.st_size, item))
    entries.sort(key=lambda entry: (entry[0], entry[1]))
    total_bytes = sum(entry[2] for entry in entries)
    remaining = len(entries)
    for _, _, size, path in entries:
        if remaining <= max_files and total_bytes <= max_dir_bytes:
            break
        try:
            path.unlink()
        except OSError:
            continue
        remaining -= 1
        total_bytes -= size


def _write_failure_artifact(
    *,
    scratch_dir: str | Path,
    task_id: str | None,
    dispatch_id: str | None,
    phase: str,
    returncode: int | None,
    duration_ms: float,
    stderr_tail: str,
    error_type: str | None,
    runtime: str | None,
    detail: str,
    output_excerpt: str,
    timed_out: bool,
    max_files: int,
    max_dir_bytes: int,
    max_file_bytes: int,
) -> Path:
    scratch_path = Path(scratch_dir)
    if not str(scratch_path).strip() or scratch_path.is_symlink():
        raise ValueError("scratch_dir must be a non-symlink path")

    logs_dir = scratch_path / "logs"
    failures_dir = logs_dir / "failures"
    for candidate in (logs_dir, failures_dir):
        if candidate.is_symlink():
            raise ValueError("failure log directory must not be a symlink")
        if candidate.exists() and not candidate.is_dir():
            raise ValueError("failure log path exists and is not a directory")

    failures_dir.mkdir(parents=True, exist_ok=True)
    scratch_real = scratch_path.resolve(strict=True)
    failures_real = failures_dir.resolve(strict=True)
    if not failures_real.is_relative_to(scratch_real):
        raise ValueError("failure log directory escaped scratch_dir")

    safe_task = _safe_filename_segment(task_id, fallback="unknown")
    safe_phase = _safe_filename_segment(phase, fallback="unknown")
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
    target = failures_real / f"{safe_task}_{safe_phase}_{ts}.log"
    suffix = 0
    while target.exists():
        suffix += 1
        target = failures_real / f"{safe_task}_{safe_phase}_{ts}_{suffix}.log"
    if target.resolve(strict=False).parent != failures_real:
        raise ValueError("failure artifact path escaped failures directory")

    lines = [
        f"timestamp={datetime.now(UTC).isoformat()}",
        "event=container_failed",
        f"task_id={sanitize_log_text(task_id or 'unknown', max_length=128) or 'unknown'}",
        f"dispatch_id={sanitize_log_text(dispatch_id or 'unknown', max_length=128) or 'unknown'}",
        f"phase={sanitize_log_text(phase, max_length=64) or 'unknown'}",
        f"runtime={sanitize_log_text(runtime or 'unknown', max_length=64) or 'unknown'}",
        f"error_type={sanitize_log_text(error_type or 'RuntimeError', max_length=128) or 'RuntimeError'}",
        f"returncode={returncode}",
        f"duration_ms={duration_ms}",
        f"timed_out={str(timed_out).lower()}",
        f"detail={detail or '<none>'}",
        f"stderr_tail={stderr_tail or '<empty>'}",
    ]
    if output_excerpt:
        lines.append("--- output_excerpt (redacted) ---")
        lines.append(output_excerpt)
    content = "\n".join(lines) + "\n"
    encoded = content.encode("utf-8", errors="replace")
    if len(encoded) > max_file_bytes:
        marker = b"\n...[truncated]\n"
        if max_file_bytes <= len(marker):
            encoded = encoded[: max(0, max_file_bytes)]
        else:
            keep = max_file_bytes - len(marker)
            encoded = encoded[:keep] + marker
        content = encoded.decode("utf-8", errors="ignore")

    target.write_text(content, encoding="utf-8")
    _prune_failure_artifacts(
        failures_real,
        max_files=max(1, max_files),
        max_dir_bytes=max(1024, max_dir_bytes),
    )
    return target


def record_container_failure(
    logger: logging.Logger,
    *,
    task_id: str | None,
    dispatch_id: str | None,
    phase: str,
    returncode: int | None,
    duration_ms: float | int,
    stderr_tail: bytes | str | None,
    scratch_dir: str | Path | None = None,
    error_type: str | None = None,
    runtime: str | None = None,
    detail: str | None = None,
    output_excerpt: bytes | str | None = None,
    timed_out: bool = False,
    max_files: int = DEFAULT_MAX_FAILURE_FILES,
    max_dir_bytes: int = DEFAULT_MAX_FAILURE_DIR_BYTES,
    max_file_bytes: int = DEFAULT_MAX_FAILURE_LOG_BYTES,
) -> Path | None:
    """Emit a redacted container_failed event and best-effort write a failure artifact."""
    safe_task_id = sanitize_log_text(task_id or "", max_length=128) or None
    safe_dispatch_id = sanitize_log_text(dispatch_id or "", max_length=128) or None
    safe_phase = sanitize_log_text(phase, max_length=64) or "unknown"
    safe_runtime = sanitize_log_text(runtime or "", max_length=64) or None
    safe_error_type = sanitize_log_text(error_type or "", max_length=128) or None
    rounded_duration = round(float(duration_ms), 1)
    safe_tail = sanitize_stderr_tail(stderr_tail)
    safe_detail = sanitize_log_text(detail or "", max_length=500)
    safe_excerpt = redact_multiline_text(output_excerpt)

    logger.error(
        "container_failed task_id=%s dispatch_id=%s phase=%s returncode=%s duration_ms=%s stderr_tail=%s",
        safe_task_id or "unknown",
        safe_dispatch_id or "unknown",
        safe_phase,
        returncode,
        rounded_duration,
        safe_tail or "<empty>",
        extra={
            "event": "container_failed",
            "task_id": safe_task_id,
            "dispatch_id": safe_dispatch_id,
            "phase": safe_phase,
            "runtime": safe_runtime,
            "error_type": safe_error_type,
            "returncode": returncode,
            "duration_ms": rounded_duration,
            "stderr_tail": safe_tail or None,
        },
    )

    if scratch_dir is None or not str(scratch_dir).strip():
        return None
    try:
        return _write_failure_artifact(
            scratch_dir=scratch_dir,
            task_id=safe_task_id,
            dispatch_id=safe_dispatch_id,
            phase=safe_phase,
            returncode=returncode,
            duration_ms=rounded_duration,
            stderr_tail=safe_tail,
            error_type=safe_error_type,
            runtime=safe_runtime,
            detail=safe_detail,
            output_excerpt=safe_excerpt,
            timed_out=timed_out,
            max_files=max_files,
            max_dir_bytes=max_dir_bytes,
            max_file_bytes=max_file_bytes,
        )
    except Exception as write_exc:
        logger.warning(
            "container_failure_artifact_write_failed task_id=%s phase=%s error_type=%s detail=%s",
            safe_task_id or "unknown",
            safe_phase,
            type(write_exc).__name__,
            sanitize_log_text(str(write_exc), max_length=300),
            extra={
                "event": "container_failure_artifact_write_failed",
                "task_id": safe_task_id,
                "dispatch_id": safe_dispatch_id,
                "phase": safe_phase,
                "error_type": type(write_exc).__name__,
            },
        )
        return None
