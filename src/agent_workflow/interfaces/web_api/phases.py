"""Layer: Interfaces/WebAPI
Responsibility: Aggregate per-phase telemetry from structured task logs for Web Admin API.
Dependencies: Standard library and observability log sanitization.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

from agent_workflow.domain.states import CiVerdict
from agent_workflow.observability.redaction import sanitize_log_text

PIPELINE_PHASES: tuple[str, ...] = (
    "prepare",
    "code",
    "test",
    "publish",
    "ci",
    "review",
)

_ACTIVE_DISPATCH_STATUSES = frozenset(
    {"DISPATCHED", "RUNNING", "IN_PROGRESS", "PENDING", "ACTIVE", "CLAIMED"}
)
_LOGFMT_KV_RE = re.compile(r'([a-zA-Z0-9_]+)=("([^"\\]*(?:\\.[^"\\]*)*)"|\S+)')


def _read_attr(entry: Any, key: str, default: str = "") -> str:
    if isinstance(entry, Mapping):
        value = entry.get(key, default)
    else:
        value = getattr(entry, key, default)
    return str(value) if value is not None else default


def _parse_logfmt_fields(message: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for match in _LOGFMT_KV_RE.finditer(message):
        key = match.group(1)
        raw_val = match.group(2)
        if raw_val.startswith('"') and raw_val.endswith('"') and len(raw_val) >= 2:
            raw_val = raw_val[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        fields[key] = raw_val
    return fields


def _parse_non_negative_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _parse_non_negative_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def _normalize_phase(raw_phase: str) -> str | None:
    cleaned = raw_phase.strip().lower()
    if cleaned in PIPELINE_PHASES:
        return cleaned
    return None


def _detect_event_name(entry_event: str, message: str) -> str:
    cleaned = entry_event.strip().lower()
    if cleaned in {"phase_started", "phase_completed"}:
        return cleaned
    first_token = message.lstrip().split(" ", 1)[0].strip().lower()
    if first_token in {"phase_started", "phase_completed"}:
        return first_token
    return cleaned


def _infer_active_phase_from_detail(task_detail: Any | None) -> str | None:
    if task_detail is None:
        return None
    latest_dispatch = (
        task_detail.get("latest_dispatch")
        if isinstance(task_detail, Mapping)
        else getattr(task_detail, "latest_dispatch", None)
    )
    if latest_dispatch is not None:
        dispatch_phase = _normalize_phase(_read_attr(latest_dispatch, "phase"))
        dispatch_status = _read_attr(latest_dispatch, "status").strip().upper()
        if dispatch_phase is not None and dispatch_status in _ACTIVE_DISPATCH_STATUSES:
            return dispatch_phase

    task_status = _read_attr(task_detail, "status").strip().upper()
    if task_status in {"CI_PENDING", "AWAITING_CI"}:
        return "ci"
    if task_status in {"IN_REVIEW", "REVIEWING", "AWAITING_REVIEW"}:
        return "review"
    return None


def _extract_ci_verdict(task_detail: Any | None) -> str | None:
    if task_detail is None:
        return None
    ci_summary = (
        task_detail.get("ci_summary")
        if isinstance(task_detail, Mapping)
        else getattr(task_detail, "ci_summary", None)
    )
    if ci_summary is None:
        return None
    verdict = _read_attr(ci_summary, "verdict").strip().upper()
    return verdict or None


def _apply_ci_verdict(
    ci_state: dict[str, Any],
    task_detail: Any | None,
) -> None:
    verdict = _extract_ci_verdict(task_detail)
    if verdict is None:
        return
    if verdict == CiVerdict.SUCCESS:
        ci_state["status"] = "done"
        ci_state["outcome"] = "PASS"
        return
    if verdict == CiVerdict.FAILURE:
        ci_state["status"] = "failed"
        ci_state["outcome"] = "FAIL"
        return
    if verdict == CiVerdict.BLOCKED:
        task_status = _read_attr(task_detail, "status").strip().upper()
        is_waiting_ci = ci_state["status"] == "active" or task_status in {
            "AWAITING_HANDOFF",
            "CI_PENDING",
            "AWAITING_CI",
        }
        ci_state["status"] = "active" if is_waiting_ci else "pending"
        ci_state["outcome"] = "WAIT"


def aggregate_phase_telemetry(
    task_id: str,
    log_entries: Iterable[Any],
    *,
    task_detail: Any | None = None,
) -> dict[str, Any]:
    """Aggregate phase_started/phase_completed log entries into pipeline telemetry."""
    state: dict[str, dict[str, Any]] = {
        phase: {
            "phase": phase,
            "status": "pending",
            "duration_ms": None,
            "total_tokens": None,
            "prompt_chars": None,
            "outcome": None,
        }
        for phase in PIPELINE_PHASES
    }

    for entry in log_entries:
        message = _read_attr(entry, "message")
        event_name = _detect_event_name(_read_attr(entry, "event"), message)
        if event_name not in {"phase_started", "phase_completed"}:
            continue

        fields = _parse_logfmt_fields(message)
        phase = _normalize_phase(_read_attr(entry, "phase")) or _normalize_phase(
            fields.get("phase", "")
        )
        if phase is None:
            continue

        item = state[phase]
        prompt_chars = _parse_non_negative_int(fields.get("prompt_chars"))
        if prompt_chars is not None:
            item["prompt_chars"] = prompt_chars

        if event_name == "phase_started":
            item["status"] = "active"
            item["outcome"] = None
            continue

        # event_name == "phase_completed"
        raw_outcome = fields.get("outcome", "")
        sanitized_outcome = (
            sanitize_log_text(raw_outcome, max_length=32).strip().lower()
        )
        outcome = sanitized_outcome or "unknown"
        item["outcome"] = outcome
        item["status"] = "done" if outcome == "success" else "failed"

        duration_ms = _parse_non_negative_float(fields.get("duration_ms"))
        if duration_ms is not None:
            prev_duration = item["duration_ms"] or 0.0
            item["duration_ms"] = round(prev_duration + duration_ms, 2)

        total_tokens = _parse_non_negative_int(fields.get("total_tokens"))
        if total_tokens is None:
            input_tokens = _parse_non_negative_int(fields.get("input_tokens"))
            output_tokens = _parse_non_negative_int(fields.get("output_tokens"))
            if input_tokens is not None or output_tokens is not None:
                total_tokens = (input_tokens or 0) + (output_tokens or 0)
        if total_tokens is not None:
            prev_tokens = item["total_tokens"] or 0
            item["total_tokens"] = prev_tokens + total_tokens

    active_phase = _infer_active_phase_from_detail(task_detail)
    if active_phase is not None and state[active_phase]["status"] == "pending":
        state[active_phase]["status"] = "active"

    _apply_ci_verdict(state["ci"], task_detail)

    phases = [state[phase] for phase in PIPELINE_PHASES]
    total_duration_ms = round(
        sum(item["duration_ms"] for item in phases if item["duration_ms"] is not None),
        2,
    )
    total_tokens = sum(
        item["total_tokens"] for item in phases if item["total_tokens"] is not None
    )

    return {
        "task_id": task_id,
        "phases": phases,
        "total_duration_ms": total_duration_ms,
        "total_tokens": total_tokens,
    }
