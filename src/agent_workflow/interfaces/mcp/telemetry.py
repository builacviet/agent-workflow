"""Layer: Interfaces/MCP
Responsibility: Record bounded, payload-free MCP tool telemetry and metrics.
Dependencies: Standard library logging, JSON and timing primitives.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from threading import Lock
from typing import Any

from agent_workflow.observability.redaction import sanitize_log_text

_LOGGER = logging.getLogger("agent_workflow.mcp.telemetry")
_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)


class ToolTelemetry:
    """Small in-process Prometheus accumulator for MCP tool calls."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._calls: dict[tuple[str, str], int] = defaultdict(int)
        self._bytes: dict[str, list[int]] = defaultdict(list)
        self._duration: dict[str, list[float]] = defaultdict(list)
        self._schema_bytes = 0
        self._previous: dict[str, str] = {}

    def set_schema_bytes(self, size: int) -> None:
        with self._lock:
            self._schema_bytes = max(0, int(size))

    def observe(self, name: str, status: str, size: int, duration: float) -> str | None:
        session = ""
        previous = None
        with self._lock:
            self._calls[(name, status)] += 1
            self._bytes[name].append(max(0, size))
            self._duration[name].append(max(0.0, duration))
            previous = self._previous.get(session)
            self._previous[session] = name
        return previous

    @staticmethod
    def _label(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

    def render(self) -> str:
        with self._lock:
            calls = dict(self._calls)
            sizes = {key: list(value) for key, value in self._bytes.items()}
            durations = {key: list(value) for key, value in self._duration.items()}
            schema = self._schema_bytes
        lines = [
            "# HELP agent_workflow_service_up Whether the service is up (1 = up).",
            "# TYPE agent_workflow_service_up gauge",
            'agent_workflow_service_up{service="mcp"} 1',
            "# HELP mcp_tool_calls_total MCP tool calls by tool and status.",
            "# TYPE mcp_tool_calls_total counter",
        ]
        for (tool, status), count in sorted(calls.items()):
            lines.append(
                f'mcp_tool_calls_total{{tool="{self._label(tool)}",status="{status}"}} {count}'
            )
        for metric, source, kind in (
            ("mcp_tool_response_bytes", sizes, "bytes"),
            ("mcp_tool_duration_seconds", durations, "duration"),
        ):
            lines.extend(
                (f"# HELP {metric} MCP tool {kind}.", f"# TYPE {metric} histogram")
            )
            for tool, values in sorted(source.items()):
                escaped = self._label(tool)
                boundaries = (
                    _BUCKETS
                    if kind == "duration"
                    else (128, 512, 2048, 8192, 32768, 131072, 524288, 2097152)
                )
                for bound in boundaries:
                    count = sum(value <= bound for value in values)
                    lines.append(
                        f'{metric}_bucket{{tool="{escaped}",le="{bound:g}"}} {count}'
                    )
                lines.append(
                    f'{metric}_bucket{{tool="{escaped}",le="+Inf"}} {len(values)}'
                )
                lines.append(f'{metric}_count{{tool="{escaped}"}} {len(values)}')
                lines.append(f'{metric}_sum{{tool="{escaped}"}} {sum(values):g}')
        lines.extend(
            (
                "# HELP mcp_tool_schema_bytes Registered MCP tool schema bytes.",
                "# TYPE mcp_tool_schema_bytes gauge",
                f"mcp_tool_schema_bytes {schema}",
            )
        )
        return "\n".join(lines) + "\n"


TELEMETRY = ToolTelemetry()


def _serialized_size(value: Any) -> int:
    try:
        return len(json.dumps(value, default=str, separators=(",", ":")).encode())
    except Exception:
        return 0


def _context_fields(args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[str, str]:
    ctx = kwargs.get("ctx")
    if ctx is None:
        for item in args:
            try:
                getattr(item, "request_context")
            except Exception:
                continue
            ctx = item
            break
    request_id = str(uuid.uuid4())
    actor = "unknown"
    try:
        request_context = getattr(ctx, "request_context", None)
    except Exception:
        # FastMCP Context raises outside an active request. Telemetry must never
        # prevent a direct tool invocation from reaching its handler.
        request_context = None
    if request_context is not None:
        request_id = str(getattr(request_context, "request_id", request_id))
        actor = str(getattr(request_context, "client_id", "unknown"))
    return sanitize_log_text(request_id, max_length=128), sanitize_log_text(
        actor, max_length=128
    )


def instrument_tool(tool_name: str, handler: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap dispatch, recording only response size, duration and safe identity fields."""

    @functools.wraps(handler)
    async def async_wrapped(*args: Any, **kwargs: Any) -> Any:
        request_id, actor = _context_fields(args, kwargs)
        started = time.perf_counter()
        status = "ok"
        result: Any = None
        error_type = None
        try:
            result = await handler(*args, **kwargs)
            return result
        except Exception as exc:
            status, error_type = "error", type(exc).__name__
            raise
        finally:
            duration = time.perf_counter() - started
            size = _serialized_size(result)
            previous = TELEMETRY.observe(tool_name, status, size, duration)
            fields = {
                "ts": time.time(),
                "request_id": request_id,
                "tool_name": tool_name,
                "actor_client": actor,
                "duration_ms": round(duration * 1000, 3),
                "response_bytes": size,
                "status": status,
                "error_type": error_type,
            }
            if previous:
                fields["prev_tool_same_session"] = previous
            _LOGGER.info(json.dumps(fields, separators=(",", ":")))

    @functools.wraps(handler)
    def sync_wrapped(*args: Any, **kwargs: Any) -> Any:
        request_id, actor = _context_fields(args, kwargs)
        started = time.perf_counter()
        status, error_type, result = "ok", None, None
        try:
            result = handler(*args, **kwargs)
            return result
        except Exception as exc:
            status, error_type = "error", type(exc).__name__
            raise
        finally:
            duration = time.perf_counter() - started
            size = _serialized_size(result)
            previous = TELEMETRY.observe(tool_name, status, size, duration)
            fields = {
                "ts": time.time(),
                "request_id": request_id,
                "tool_name": tool_name,
                "actor_client": actor,
                "duration_ms": round(duration * 1000, 3),
                "response_bytes": size,
                "status": status,
                "error_type": error_type,
            }
            if previous:
                fields["prev_tool_same_session"] = previous
            _LOGGER.info(json.dumps(fields, separators=(",", ":")))

    return async_wrapped if asyncio.iscoroutinefunction(handler) else sync_wrapped
