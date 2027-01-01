"""Layer: Infrastructure
Responsibility: Read bounded redacted task logs from Loki with local JSONL fallback.
Dependencies: httpx, Python file IO, Domain errors and observability redaction.
"""

from __future__ import annotations

import json
import math
import re
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from time import time

import httpx

from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.observability.redaction import sanitize_log_text

_TASK_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


@dataclass(frozen=True)
class LogEntry:
    ts: str
    level: str
    phase: str
    event: str
    message: str
    timestamp_ns: int | None = None


def _parse_log_json_line(raw_line: str) -> LogEntry | None:
    try:
        data = json.loads(raw_line)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    ts = str(data.get("ts") or data.get("timestamp") or "-")
    level = str(data.get("level") or "INFO").upper()
    phase = str(data.get("phase") or "-")
    event = str(data.get("event") or "-")
    message = str(data.get("message") or "")
    return LogEntry(
        ts=sanitize_log_text(ts, max_length=64) or "-",
        level=sanitize_log_text(level, max_length=16) or "INFO",
        phase=sanitize_log_text(phase, max_length=32) or "-",
        event=sanitize_log_text(event, max_length=64) or "-",
        message=sanitize_log_text(message, max_length=500),
    )


def _timestamp_ns(value: str) -> int | None:
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
        fraction = re.search(r"\.(\d+)", value)
        nanos = int(fraction[1][:9].ljust(9, "0")) if fraction else 0
        return int(stamp.timestamp()) * 1_000_000_000 + nanos
    except (ValueError, OverflowError, OSError):
        return None


class TaskLogReader:
    """Read task-scoped structured logs from Loki with controller.jsonl fallback."""

    def __init__(
        self,
        *,
        loki_url: str | None = None,
        controller_log_path: Path | None = None,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._loki_url = loki_url.rstrip("/") if loki_url else None
        self._controller_log_path = controller_log_path
        self._timeout = timeout
        self._transport = transport

    def read_task_logs(
        self,
        task_id: str,
        *,
        limit: int = 100,
        since_ns: int | None = None,
        created_at: float | None = None,
        updated_at: float | None = None,
        status: str | None = None,
    ) -> list[LogEntry]:
        entries, _ = self.read_with_source(
            task_id,
            limit=limit,
            since_ns=since_ns,
            created_at=created_at,
            updated_at=updated_at,
            status=status,
        )
        return entries

    def read_with_source(
        self,
        task_id: str,
        *,
        limit: int = 100,
        since_ns: int | None = None,
        created_at: float | None = None,
        updated_at: float | None = None,
        status: str | None = None,
    ) -> tuple[list[LogEntry], str]:
        if not isinstance(task_id, str) or not _TASK_ID_RE.fullmatch(task_id):
            raise BusinessRuleError("invalid task_id format")
        if type(limit) is not int or not 0 <= limit <= 500:
            raise BusinessRuleError("limit must be between 0 and 500")
        if since_ns is not None and (type(since_ns) is not int or since_ns < 0):
            raise BusinessRuleError("invalid log cursor")
        for stamp in (created_at, updated_at):
            if stamp is not None and (
                type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0
            ):
                raise BusinessRuleError("invalid task lifecycle timestamp")
        if limit == 0:
            return [], "unavailable"
        now = time()
        start = max(
            0,
            int(
                ((created_at - 300) if created_at is not None else now - 604800)
                * 1_000_000_000
            ),
        )
        end = int(now * 1_000_000_000)
        if (
            status
            in {
                "APPROVED",
                "MERGED",
                "CANCELLED",
                "BLOCKED",
                "PRE_PUBLISH_BLOCKED",
                "ESCALATED",
            }
            and updated_at is not None
        ):
            end = min(end, int((updated_at + 300) * 1_000_000_000))
        if since_ns is not None:
            start = max(start, since_ns + 1)
        if start > end:
            return [], "unavailable"
        loki_entries = None
        if self._loki_url:
            loki_entries = self._query_loki(
                task_id,
                limit=limit,
                start_ns=start,
                end_ns=end,
                incremental=since_ns is not None,
            )
            if loki_entries:
                return loki_entries, "loki"
        entries = self._read_jsonl_fallback(
            task_id,
            limit=limit,
            start_ns=start,
            end_ns=end,
            incremental=since_ns is not None,
            filter_window=created_at is not None or since_ns is not None,
        )
        if entries is not None:
            return entries, "jsonl"
        if loki_entries is not None:
            return [], "loki"
        return [], "unavailable"

    def _query_loki(
        self, task_id: str, *, limit: int, start_ns: int, end_ns: int, incremental: bool
    ) -> list[LogEntry] | None:
        query = (
            f'{{job=~"agent-workflow.*"}} |= "{task_id}" | json | task_id="{task_id}"'
        )
        url = f"{self._loki_url}/loki/api/v1/query_range"
        try:
            with httpx.Client(
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = client.get(
                    url,
                    params={
                        "query": query,
                        "limit": str(limit),
                        "direction": "FORWARD" if incremental else "BACKWARD",
                        "start": str(start_ns),
                        "end": str(end_ns),
                    },
                )
            if response.status_code != 200:
                return None
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return None

        if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            return None
        results = payload["data"].get("result", [])
        if not isinstance(results, list):
            return None
        dated: list[tuple[int, LogEntry]] = []
        for stream in results:
            values = stream.get("values", []) if isinstance(stream, dict) else []
            if not isinstance(values, list):
                return None
            for item in values:
                if (
                    isinstance(item, list)
                    and len(item) >= 2
                    and isinstance(item[1], str)
                ):
                    parsed = _parse_log_json_line(item[1])
                    if parsed is not None:
                        try:
                            ts_ns = int(item[0])
                        except (TypeError, ValueError):
                            continue
                        dated.append((ts_ns, replace(parsed, timestamp_ns=ts_ns)))
        dated.sort(key=lambda pair: pair[0])
        return [
            entry for _, entry in (dated[:limit] if incremental else dated[-limit:])
        ]

    def _read_jsonl_fallback(
        self,
        task_id: str,
        *,
        limit: int,
        start_ns: int,
        end_ns: int,
        incremental: bool,
        filter_window: bool,
    ) -> list[LogEntry] | None:
        path = self._controller_log_path
        if path is None or not path.is_file():
            return None
        entries: deque[LogEntry] = deque(maxlen=limit)
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        raw = json.loads(stripped)
                    except ValueError:
                        continue
                    if not isinstance(raw, dict) or raw.get("task_id") != task_id:
                        continue
                    parsed = _parse_log_json_line(stripped)
                    if parsed is not None:
                        ts_ns = _timestamp_ns(parsed.ts)
                        if filter_window and (
                            ts_ns is None or not start_ns <= ts_ns <= end_ns
                        ):
                            continue
                        entries.append(replace(parsed, timestamp_ns=ts_ns))
                        if incremental and len(entries) == limit:
                            break
        except OSError:
            return None
        return list(entries)
