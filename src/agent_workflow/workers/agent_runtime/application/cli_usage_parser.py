"""Layer: Application
Responsibility: Best-effort parse token usage and tool-call metadata from worker CLI outputs.
Dependencies: Python standard library only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass

_TELEMETRY_PREFIX = "WFC_TELEMETRY:"

_CODEX_TOKENS_USED_RE = re.compile(r"(?i)\btokens\s+used\b\s*[:\n\r]+\s*([0-9][0-9,]*)")
_KV_INT_PATTERNS: dict[str, re.Pattern[str]] = {
    "input_tokens": re.compile(
        r"(?i)\b(?:input_tokens|prompt_tokens)\s*[=:]\s*([0-9][0-9,]*)"
    ),
    "output_tokens": re.compile(
        r"(?i)\b(?:output_tokens|completion_tokens)\s*[=:]\s*([0-9][0-9,]*)"
    ),
    "cached_tokens": re.compile(
        r"(?i)\b(?:cached_tokens|cached_input_tokens)\s*[=:]\s*([0-9][0-9,]*)"
    ),
    "total_tokens": re.compile(r"(?i)\btotal_tokens\s*[=:]\s*([0-9][0-9,]*)"),
    "turns_count": re.compile(
        r"(?i)\b(?:turns_count|num_turns)\s*[=:]\s*([0-9][0-9,]*)"
    ),
    "tool_calls_count": re.compile(
        r"(?i)\b(?:tool_calls_count|num_tool_calls)\s*[=:]\s*([0-9][0-9,]*)"
    ),
    "tool_error_count": re.compile(
        r"(?i)\b(?:tool_error_count|tool_errors)\s*[=:]\s*([0-9][0-9,]*)"
    ),
}


@dataclass(frozen=True)
class CliUsageMetrics:
    """Best-effort CLI usage metadata; missing fields remain None."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    total_tokens: int | None = None
    turns_count: int | None = None
    tool_calls_count: int | None = None
    tool_error_count: int | None = None

    def to_dict(self) -> dict[str, int]:
        """Return only non-None integer metrics."""
        fields = (
            ("input_tokens", self.input_tokens),
            ("output_tokens", self.output_tokens),
            ("cached_tokens", self.cached_tokens),
            ("total_tokens", self.total_tokens),
            ("turns_count", self.turns_count),
            ("tool_calls_count", self.tool_calls_count),
            ("tool_error_count", self.tool_error_count),
        )
        return {key: val for key, val in fields if val is not None}

    def has_any(self) -> bool:
        return bool(self.to_dict())


def _non_neg_int(value: object) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def _sum_opt(current: int | None, addition: int | None) -> int | None:
    if addition is None:
        return current
    return addition if current is None else current + addition


def _first_int(mapping: Mapping[str, object], *keys: str) -> int | None:
    for key in keys:
        val = _non_neg_int(mapping.get(key))
        if val is not None:
            return val
    return None


def _extract_from_usage_dict(usage: Mapping[str, object]) -> CliUsageMetrics:
    input_tokens = _first_int(
        usage, "input_tokens", "prompt_tokens", "promptTokenCount", "input"
    )
    output_tokens = _first_int(
        usage,
        "output_tokens",
        "completion_tokens",
        "candidatesTokenCount",
        "candidates",
        "output",
    )
    cached_tokens = _first_int(
        usage,
        "cached_tokens",
        "cached_input_tokens",
        "cache_read_input_tokens",
        "cachedContentTokenCount",
        "cached",
    )
    total_tokens = _first_int(usage, "total_tokens", "totalTokenCount", "total")
    return CliUsageMetrics(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        total_tokens=total_tokens,
    )


def _merge_metrics(base: CliUsageMetrics, overlay: CliUsageMetrics) -> CliUsageMetrics:
    return CliUsageMetrics(
        input_tokens=base.input_tokens
        if base.input_tokens is not None
        else overlay.input_tokens,
        output_tokens=base.output_tokens
        if base.output_tokens is not None
        else overlay.output_tokens,
        cached_tokens=base.cached_tokens
        if base.cached_tokens is not None
        else overlay.cached_tokens,
        total_tokens=base.total_tokens
        if base.total_tokens is not None
        else overlay.total_tokens,
        turns_count=base.turns_count
        if base.turns_count is not None
        else overlay.turns_count,
        tool_calls_count=base.tool_calls_count
        if base.tool_calls_count is not None
        else overlay.tool_calls_count,
        tool_error_count=base.tool_error_count
        if base.tool_error_count is not None
        else overlay.tool_error_count,
    )


def _parse_json_envelope(data: Mapping[str, object]) -> CliUsageMetrics:
    metrics = CliUsageMetrics()

    for key in ("usage", "usageMetadata", "usage_metadata"):
        nested = data.get(key)
        if isinstance(nested, Mapping):
            metrics = _merge_metrics(metrics, _extract_from_usage_dict(nested))

    stats = data.get("stats")
    if isinstance(stats, Mapping):
        models = stats.get("models")
        if isinstance(models, Mapping):
            inp: int | None = None
            out: int | None = None
            cached: int | None = None
            total: int | None = None
            for model_entry in models.values():
                if not isinstance(model_entry, Mapping):
                    continue
                tokens = model_entry.get("tokens")
                if isinstance(tokens, Mapping):
                    parsed_tokens = _extract_from_usage_dict(tokens)
                    inp = _sum_opt(inp, parsed_tokens.input_tokens)
                    out = _sum_opt(out, parsed_tokens.output_tokens)
                    cached = _sum_opt(cached, parsed_tokens.cached_tokens)
                    total = _sum_opt(total, parsed_tokens.total_tokens)
            metrics = _merge_metrics(
                metrics,
                CliUsageMetrics(
                    input_tokens=inp,
                    output_tokens=out,
                    cached_tokens=cached,
                    total_tokens=total,
                ),
            )
        tools = stats.get("tools")
        if isinstance(tools, Mapping):
            metrics = _merge_metrics(
                metrics,
                CliUsageMetrics(
                    tool_calls_count=_first_int(
                        tools, "totalCalls", "total_calls", "calls"
                    ),
                    tool_error_count=_first_int(
                        tools, "totalFail", "total_fail", "errors"
                    ),
                ),
            )
        metrics = _merge_metrics(
            metrics,
            CliUsageMetrics(
                turns_count=_first_int(stats, "turns_count", "num_turns", "turns")
            ),
        )

    turns_count = _first_int(data, "turns_count", "num_turns", "turns")
    tool_calls_count = _first_int(data, "tool_calls_count", "num_tool_calls")
    if tool_calls_count is None and isinstance(data.get("tool_calls"), list):
        tool_calls_count = len(data["tool_calls"])  # type: ignore[arg-type]
    tool_error_count = _first_int(data, "tool_error_count", "tool_errors")

    return _merge_metrics(
        metrics,
        CliUsageMetrics(
            turns_count=turns_count,
            tool_calls_count=tool_calls_count,
            tool_error_count=tool_error_count,
        ),
    )


def _parse_codex_jsonl(text: str) -> CliUsageMetrics:
    inp: int | None = None
    out: int | None = None
    cached: int | None = None
    total: int | None = None
    turns: int | None = None
    tool_calls: int | None = None
    tool_errors: int | None = None

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            event = json.loads(stripped)
        except (TypeError, ValueError):
            continue
        if not isinstance(event, Mapping):
            continue
        event_type = event.get("type")
        if event_type == "turn.completed":
            turns = _sum_opt(turns, 1)
            usage = event.get("usage")
            if isinstance(usage, Mapping):
                parsed = _extract_from_usage_dict(usage)
                inp = _sum_opt(inp, parsed.input_tokens)
                out = _sum_opt(out, parsed.output_tokens)
                cached = _sum_opt(cached, parsed.cached_tokens)
                total = _sum_opt(total, parsed.total_tokens)
        elif event_type == "item.completed":
            item = event.get("item")
            if isinstance(item, Mapping) and item.get("type") in {
                "command_execution",
                "mcp_tool_call",
                "tool_call",
            }:
                tool_calls = _sum_opt(tool_calls, 1)
                exit_code = item.get("exit_code")
                status = item.get("status")
                if (type(exit_code) is int and exit_code != 0) or status == "failed":
                    tool_errors = _sum_opt(tool_errors, 1)
                elif tool_errors is None and (
                    type(exit_code) is int or isinstance(status, str)
                ):
                    tool_errors = 0

    return CliUsageMetrics(
        input_tokens=inp,
        output_tokens=out,
        cached_tokens=cached,
        total_tokens=total,
        turns_count=turns,
        tool_calls_count=tool_calls,
        tool_error_count=tool_errors,
    )


def _parse_text_kv(text: str) -> CliUsageMetrics:
    parsed_vals: dict[str, int | None] = {}
    for field, pattern in _KV_INT_PATTERNS.items():
        match = pattern.search(text)
        if match:
            try:
                parsed_vals[field] = int(match.group(1).replace(",", ""))
            except ValueError:
                parsed_vals[field] = None
        else:
            parsed_vals[field] = None

    if parsed_vals["total_tokens"] is None:
        tokens_match = _CODEX_TOKENS_USED_RE.search(text)
        if tokens_match:
            try:
                parsed_vals["total_tokens"] = int(
                    tokens_match.group(1).replace(",", "")
                )
            except ValueError:
                pass

    return CliUsageMetrics(
        input_tokens=parsed_vals["input_tokens"],
        output_tokens=parsed_vals["output_tokens"],
        cached_tokens=parsed_vals["cached_tokens"],
        total_tokens=parsed_vals["total_tokens"],
        turns_count=parsed_vals["turns_count"],
        tool_calls_count=parsed_vals["tool_calls_count"],
        tool_error_count=parsed_vals["tool_error_count"],
    )


def parse_cli_usage(
    runtime: str,
    *,
    stdout: object = None,
    stderr: object = None,
) -> CliUsageMetrics:
    """Best-effort parse token/turn/tool metrics from CLI stdout/stderr without ever failing."""
    metrics = CliUsageMetrics()
    try:
        if isinstance(stdout, str) and stdout.strip():
            try:
                parsed = json.loads(stdout)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, Mapping):
                metrics = _merge_metrics(metrics, _parse_json_envelope(parsed))
            elif runtime == "codex":
                metrics = _merge_metrics(metrics, _parse_codex_jsonl(stdout))

        if isinstance(stderr, str) and stderr.strip():
            if runtime == "codex":
                metrics = _merge_metrics(metrics, _parse_codex_jsonl(stderr))
            metrics = _merge_metrics(metrics, _parse_text_kv(stderr))
    except Exception:
        return CliUsageMetrics()
    return metrics


def encode_telemetry_line(metrics: CliUsageMetrics) -> str | None:
    """Encode non-None usage metrics as a single WFC_TELEMETRY JSON line, or None."""
    payload = metrics.to_dict()
    if not payload:
        return None
    return _TELEMETRY_PREFIX + json.dumps(
        payload, separators=(",", ":"), sort_keys=True
    )


def receipt_telemetry(metrics: CliUsageMetrics) -> dict[str, int] | None:
    """Map best-effort CLI metrics to the compact receipt v2 shape."""
    values: dict[str, int] = {}
    if metrics.total_tokens is not None:
        values["tokens"] = metrics.total_tokens
    if metrics.turns_count is not None:
        values["turns"] = metrics.turns_count
    if metrics.tool_calls_count is not None:
        values["tool_calls"] = metrics.tool_calls_count
    return values or None
