"""Layer: Interfaces/WebAPI
Responsibility: Format and stream Server-Sent Events (SSE) for task status toasts and task logs.
Dependencies: AnyIO, observability redaction, and Web API backend protocol.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import anyio

from agent_workflow.observability.redaction import sanitize_log_text

_ERROR_STATUSES = frozenset(
    {"BLOCKED", "PRE_PUBLISH_BLOCKED", "ESCALATED", "CANCELLED"}
)
_SUCCESS_STATUSES = frozenset({"APPROVED", "MERGED"})


def format_sse_event(
    *,
    event: str,
    data: dict[str, Any],
    event_id: int | str | None = None,
) -> str:
    """Encode a single SSE frame."""
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, separators=(',', ':'), allow_nan=False)}")
    return "\n".join(lines) + "\n\n"


def build_task_toast_payload(item: Any) -> dict[str, Any]:
    """Build a toast-friendly JSON payload for a TaskEventItem."""
    next_status = str(item.next_status)
    action = str(item.action)
    if next_status in _ERROR_STATUSES or "BLOCKED" in action:
        level = "error"
    elif next_status in _SUCCESS_STATUSES:
        level = "success"
    else:
        level = "info"

    prev = item.previous_status
    transition = f"{prev} -> {next_status}" if prev else next_status
    return {
        "event_id": item.event_id,
        "task_id": item.task_id,
        "previous_status": prev,
        "next_status": next_status,
        "action": action,
        "sha": item.sha,
        "timestamp": item.timestamp,
        "toast": {
            "level": level,
            "title": f"{item.task_id}: {next_status}",
            "message": f"{action} ({transition})",
        },
    }


def format_log_line(entry: Any) -> str:
    """Format a log entry into one compact redacted line: ts [level] [phase] event message."""
    ts = sanitize_log_text(str(entry.ts or "-"), max_length=64) or "-"
    level = sanitize_log_text(str(entry.level or "INFO"), max_length=16) or "INFO"
    phase = sanitize_log_text(str(entry.phase or "-"), max_length=32) or "-"
    event = sanitize_log_text(str(entry.event or "-"), max_length=64) or "-"
    message = sanitize_log_text(str(entry.message or ""), max_length=500)
    raw_line = f"{ts} [{level}] [{phase}] {event}"
    if message:
        raw_line = f"{raw_line} {message}"
    return raw_line[:1000]


async def stream_task_events(
    list_events: Callable[[int, int], Any],
    *,
    since_event_id: int = 0,
    poll_interval: float = 1.0,
    max_iterations: int | None = None,
) -> AsyncIterator[str]:
    """Yield SSE frames for new task status transitions."""
    cursor = since_event_id
    iteration = 0
    while max_iterations is None or iteration < max_iterations:
        iteration += 1
        events = await anyio.to_thread.run_sync(list_events, cursor, 50)
        if events:
            for item in events:
                cursor = max(cursor, int(item.event_id))
                yield format_sse_event(
                    event="task_status",
                    data=build_task_toast_payload(item),
                    event_id=item.event_id,
                )
        else:
            yield ": keepalive\n\n"
        if max_iterations is not None and iteration >= max_iterations:
            break
        await anyio.sleep(poll_interval)


async def stream_task_logs(
    read_logs: Callable[[str, int], Any],
    *,
    task_id: str,
    poll_interval: float = 1.0,
    max_iterations: int | None = None,
    limit: int = 100,
    read_logs_since: Callable[[str, int, int], Any] | None = None,
) -> AsyncIterator[str]:
    """Yield SSE frames for compact redacted log lines scoped to task_id."""
    cursor: int | None = None
    seen: set[str] = set()
    iteration = 0
    while max_iterations is None or iteration < max_iterations:
        iteration += 1
        if cursor is not None and read_logs_since is not None:
            entries = await asyncio.to_thread(read_logs_since, task_id, limit, cursor)
        else:
            entries = await asyncio.to_thread(read_logs, task_id, limit)
        emitted = False
        batch_seen: set[str] = set()
        for entry in entries:
            line = format_log_line(entry)
            stamp = getattr(entry, "timestamp_ns", None)
            if stamp is not None:
                if cursor is not None and stamp <= cursor:
                    continue
            elif line in seen:
                continue
            batch_seen.add(line)
            emitted = True
            yield format_sse_event(event="log", data={"task_id": task_id, "line": line})
        stamps = [
            entry.timestamp_ns
            for entry in entries
            if getattr(entry, "timestamp_ns", None) is not None
        ]
        if stamps:
            cursor = max(stamps + ([cursor] if cursor is not None else []))
        if batch_seen:
            seen = batch_seen
        if not emitted:
            yield ": keepalive\n\n"
        if max_iterations is not None and iteration >= max_iterations:
            break
        await anyio.sleep(poll_interval)
