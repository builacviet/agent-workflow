"""Layer: Application
Responsibility: Emit zero-LLM structured phase telemetry events and measure workspace diff metrics.
Dependencies: Python standard library and shared runtime error contracts.
"""

from __future__ import annotations

import difflib
import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from agent_workflow.application.exceptions import RuntimeExecutionError

_SKIP_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".venv", ".runtime"})
_MAX_DIFF_FILE_BYTES = 262_144
_TELEMETRY_PREFIX = "WFC_TELEMETRY:"
_STAGE_TIMINGS_PREFIX = "WFC_STAGE_TIMINGS:"


@dataclass(frozen=True)
class PhaseTelemetryPayload:
    """Sanitized numeric/metadata telemetry for a single phase lifecycle event."""

    task_id: str
    dispatch_id: str
    phase: str
    round: int | None
    runtime: str
    model: str
    effort: str | None
    duration_ms: float | None = None
    outcome: str | None = None
    prompt_chars: int | None = None
    bundle_chars: int | None = None
    diff_chars: int | None = None
    files_changed_count: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    total_tokens: int | None = None
    turns_count: int | None = None
    tool_calls_count: int | None = None
    tool_error_count: int | None = None


def classify_phase_outcome(exc: BaseException | None) -> str:
    """Classify a phase outcome into 'success', 'timeout', or 'failed'."""
    if exc is None:
        return "success"
    if bool(getattr(exc, "container_timed_out", False)):
        return "timeout"
    if getattr(exc, "container_returncode", None) == 124:
        return "timeout"
    # Keep the Application layer free of subprocess imports. TimeoutExpired is
    # still recognized by its standard-library type identity.
    if isinstance(exc, TimeoutError) or (
        type(exc).__module__ == "subprocess" and type(exc).__name__ == "TimeoutExpired"
    ):
        return "timeout"
    # RuntimeExecutionError messages are authored by the runtime boundary. Do
    # not scan arbitrary exception text: it may include captured pytest output.
    message = str(exc).lower()
    if (
        isinstance(exc, RuntimeExecutionError)
        and message.startswith(("runtime ", "container ", "docker "))
        and any(signal in message for signal in (" timed out", " timeout", "deadline"))
    ):
        return "timeout"
    return "failed"


def _format_logfmt_value(value: object) -> str:
    if isinstance(value, str):
        if any(ch.isspace() or ch in {'"', "="} for ch in value) or not value:
            return json.dumps(value, ensure_ascii=True)
        return value
    return str(value)


def _build_log_parts(
    event: str,
    payload: PhaseTelemetryPayload,
) -> tuple[str, dict[str, object]]:
    fields: list[tuple[str, object]] = [
        ("task_id", payload.task_id),
        ("dispatch_id", payload.dispatch_id),
        ("phase", payload.phase),
        ("round", payload.round),
        ("runtime", payload.runtime),
        ("model", payload.model),
        ("effort", payload.effort),
        ("duration_ms", payload.duration_ms),
        ("outcome", payload.outcome),
        ("prompt_chars", payload.prompt_chars),
        ("bundle_chars", payload.bundle_chars),
        ("diff_chars", payload.diff_chars),
        ("files_changed_count", payload.files_changed_count),
        ("input_tokens", payload.input_tokens),
        ("output_tokens", payload.output_tokens),
        ("cached_tokens", payload.cached_tokens),
        ("total_tokens", payload.total_tokens),
        ("turns_count", payload.turns_count),
        ("tool_calls_count", payload.tool_calls_count),
        ("tool_error_count", payload.tool_error_count),
    ]
    logfmt_tokens = [event]
    extra: dict[str, object] = {"event": event}
    for key, val in fields:
        extra[key] = val
        if val is not None:
            logfmt_tokens.append(f"{key}={_format_logfmt_value(val)}")
    return " ".join(logfmt_tokens), extra


def emit_phase_started(
    target_logger: logging.Logger,
    payload: PhaseTelemetryPayload,
) -> None:
    """Emit a structured zero-LLM phase_started event."""
    message, extra = _build_log_parts("phase_started", payload)
    target_logger.info("%s", message, extra=extra)


def emit_phase_completed(
    target_logger: logging.Logger,
    payload: PhaseTelemetryPayload,
) -> None:
    """Emit a structured zero-LLM phase_completed event."""
    level = logging.INFO if payload.outcome == "success" else logging.WARNING
    message, extra = _build_log_parts("phase_completed", payload)
    target_logger.log(level, "%s", message, extra=extra)


def snapshot_workspace_files(root: object) -> dict[str, bytes] | None:
    """Capture bounded regular-file contents under a workspace root for diff sizing."""
    if not isinstance(root, Path) or not root.is_dir():
        return None
    snapshot: dict[str, bytes] = {}
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                name
                for name in dirnames
                if name not in _SKIP_DIRS and not (Path(dirpath) / name).is_symlink()
            ]
            for filename in filenames:
                path = Path(dirpath) / filename
                if path.is_symlink():
                    continue
                try:
                    stat = path.stat()
                    if stat.st_size > _MAX_DIFF_FILE_BYTES:
                        snapshot[path.relative_to(root).as_posix()] = (
                            f"__SIZE__:{stat.st_size}:{stat.st_mtime_ns}".encode()
                        )
                    else:
                        snapshot[path.relative_to(root).as_posix()] = path.read_bytes()
                except OSError:
                    continue
    except OSError:
        return None
    return snapshot


def measure_workspace_diff(
    before: dict[str, bytes] | None,
    root: object,
) -> tuple[int | None, int | None]:
    """Compute (diff_chars, files_changed_count) between two workspace snapshots."""
    if before is None:
        return None, None
    after = snapshot_workspace_files(root)
    if after is None:
        return None, None
    all_paths = set(before) | set(after)
    files_changed = 0
    diff_chars = 0
    for rel_path in all_paths:
        old_bytes = before.get(rel_path)
        new_bytes = after.get(rel_path)
        if old_bytes == new_bytes:
            continue
        files_changed += 1
        old_text = (
            old_bytes.decode("utf-8", errors="replace").splitlines()
            if old_bytes is not None
            else []
        )
        new_text = (
            new_bytes.decode("utf-8", errors="replace").splitlines()
            if new_bytes is not None
            else []
        )
        for line in difflib.unified_diff(old_text, new_text, n=0):
            if line.startswith(("---", "+++", "@@")):
                continue
            diff_chars += len(line)
    return diff_chars, files_changed


def parse_telemetry_from_stderr(stderr: object) -> dict[str, int]:
    """Extract sanitized integer usage metrics from a WFC_TELEMETRY stderr line."""
    if not isinstance(stderr, str) or _TELEMETRY_PREFIX not in stderr:
        return {}
    allowed_keys = (
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "total_tokens",
        "turns_count",
        "tool_calls_count",
        "tool_error_count",
    )
    for line in reversed(stderr.splitlines()):
        stripped = line.strip()
        if not stripped.startswith(_TELEMETRY_PREFIX):
            continue
        raw_json = stripped[len(_TELEMETRY_PREFIX) :].strip()
        try:
            parsed = json.loads(raw_json)
        except (TypeError, ValueError):
            continue
        if not isinstance(parsed, Mapping):
            continue
        result: dict[str, int] = {}
        for key in allowed_keys:
            val = parsed.get(key)
            if type(val) is int and val >= 0:
                result[key] = val
        return result
    return {}


@dataclass(frozen=True)
class StageSubstepTimings:
    """Validated numeric substep timings parsed from trusted_git stage output."""

    phase: str
    substeps: dict[str, float]
    cache_hit: bool | None = None


def parse_stage_timings(raw_output: object) -> StageSubstepTimings | None:
    """Extract sanitized substep duration_ms metrics from WFC_STAGE_TIMINGS output."""
    if isinstance(raw_output, (bytes, bytearray)):
        text = bytes(raw_output).decode("utf-8", errors="replace")
    elif isinstance(raw_output, str):
        text = raw_output
    else:
        return None
    if _STAGE_TIMINGS_PREFIX not in text:
        return None
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if not stripped.startswith(_STAGE_TIMINGS_PREFIX):
            continue
        raw_json = stripped[len(_STAGE_TIMINGS_PREFIX) :].strip()
        try:
            parsed = json.loads(raw_json)
        except (TypeError, ValueError):
            continue
        if not isinstance(parsed, Mapping):
            continue
        phase = parsed.get("phase")
        raw_substeps = parsed.get("substeps")
        if phase not in {"prepare", "publish"} or not isinstance(raw_substeps, Mapping):
            continue
        substeps: dict[str, float] = {}
        for key, val in raw_substeps.items():
            if isinstance(key, str) and key and type(val) in (int, float) and val >= 0:
                substeps[key] = round(float(val), 1)
        if not substeps:
            continue
        raw_cache_hit = parsed.get("cache_hit")
        cache_hit = raw_cache_hit if isinstance(raw_cache_hit, bool) else None
        return StageSubstepTimings(phase=phase, substeps=substeps, cache_hit=cache_hit)
    return None


def emit_phase_substeps(
    target_logger: logging.Logger,
    *,
    task_id: str,
    dispatch_id: str,
    round_num: int | None,
    timings: StageSubstepTimings,
) -> None:
    """Emit structured logfmt phase_substep events for Grafana breakdown."""
    for raw_key, duration_ms in timings.substeps.items():
        substep = raw_key[:-3] if raw_key.endswith("_ms") else raw_key
        fields: list[tuple[str, object]] = [
            ("task_id", task_id),
            ("dispatch_id", dispatch_id),
            ("phase", timings.phase),
            ("round", round_num),
            ("substep", substep),
            ("duration_ms", duration_ms),
            ("cache_hit", timings.cache_hit if timings.phase == "prepare" else None),
        ]
        tokens = ["phase_substep"]
        extra: dict[str, object] = {"event": "phase_substep"}
        for key, val in fields:
            extra[key] = val
            if val is not None:
                tokens.append(f"{key}={_format_logfmt_value(val)}")
        target_logger.info("%s", " ".join(tokens), extra=extra)
