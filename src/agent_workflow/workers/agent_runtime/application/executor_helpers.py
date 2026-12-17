"""Layer: Application
Responsibility: Shared worker executor helpers for stderr sanitization, safe diagnostics and review verdict JSON extraction.
Dependencies: Standard library and canonical application exceptions.
"""

import json
import re
from collections.abc import Callable
from typing import NoReturn

from agent_workflow.application.exceptions import RuntimeExecutionError

PLUGIN_RUNTIME_ENV = "WFC_PLUGIN_RUNTIME"
PLUGIN_MODEL_ENV = "WFC_PLUGIN_MODEL"
PLUGIN_EFFORT_ENV = "WFC_PLUGIN_EFFORT"

_MAX_STDERR_CHARS = 500
_MAX_DIAGNOSTIC_CHARS = 590
_SECRET_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bya29\.[0-9A-Za-z._-]+\b"), "[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{8,}\b"), "[REDACTED]"),
    (
        re.compile(
            r"(?i)([\"']?(?:api[_-]?key|token|secret|password)[\"']?\s*[=:]\s*)"
            r"(?!\[REDACTED\])"
            r"(?:([\"'])(?:\\.|(?!\2).)*\2|[\"'][^\s,;]*|[^\s,;\"'\}\]]+)"
        ),
        r"\1[REDACTED]",
    ),
)
_REQUIRED_VERDICT_KEYS = frozenset(
    {"verdict", "summary", "findings", "blocking_count", "reviewed_head_sha"}
)
_FENCED_JSON_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def _sanitize_text(raw: object, *, max_chars: int, keep_tail: bool) -> str:
    """Normalize whitespace, redact secret patterns, and bound text length."""
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    elif isinstance(raw, str):
        text = raw
    else:
        return ""
    cleaned = " ".join(text.split())
    if not cleaned:
        return ""
    for pattern, replacement in _SECRET_REPLACEMENTS:
        cleaned = pattern.sub(replacement, cleaned)
    if len(cleaned) > max_chars:
        if keep_tail:
            cleaned = "..." + cleaned[-(max_chars - 3) :]
        else:
            cleaned = cleaned[: max_chars - 3] + "..."
    return cleaned


def sanitize_stderr(raw: object) -> str:
    """Normalize whitespace, redact secret patterns, and bound stderr length."""
    return _sanitize_text(raw, max_chars=_MAX_STDERR_CHARS, keep_tail=True)


def sanitize_diagnostic(raw: object) -> str:
    """Normalize whitespace, redact secret patterns, and bound safe diagnostics."""
    return _sanitize_text(raw, max_chars=_MAX_DIAGNOSTIC_CHARS, keep_tail=False)


class SafeRuntimeExecutionError(RuntimeExecutionError):
    """RuntimeExecutionError carrying an explicitly sanitized, bounded diagnostic."""

    def __init__(self, message: str) -> None:
        sanitized = sanitize_diagnostic(message)
        self.safe_message = sanitized
        super().__init__(sanitized or "agent runtime failed")


def extract_verdict_json(
    raw_stdout: object,
    *,
    fail_fn: Callable[[str], NoReturn],
    envelope_keys: tuple[str, ...] = ("structured_output", "result", "response"),
) -> str:
    """Extract and validate a ReviewVerdictPayload JSON string from CLI stdout."""
    if not isinstance(raw_stdout, str) or not raw_stdout.strip():
        fail_fn("empty review output")
    try:
        parsed = json.loads(raw_stdout)
    except (TypeError, ValueError):
        fail_fn("non-JSON review output")
    if not isinstance(parsed, dict):
        fail_fn("review output must be a JSON object")

    candidate: object = parsed
    if "verdict" not in parsed:
        for envelope_key in envelope_keys:
            if envelope_key in parsed:
                inner = parsed[envelope_key]
                if isinstance(inner, str):
                    text = inner.strip()
                    fenced = _FENCED_JSON_RE.match(text)
                    if fenced:
                        text = fenced.group(1)
                    try:
                        candidate = json.loads(text)
                    except (TypeError, ValueError):
                        fail_fn(f"non-JSON review {envelope_key} envelope")
                elif isinstance(inner, dict):
                    candidate = inner
                else:
                    fail_fn(f"invalid review {envelope_key} envelope")
                break

    if not isinstance(candidate, dict):
        fail_fn("review verdict must be a JSON object")
    if not _REQUIRED_VERDICT_KEYS.issubset(candidate.keys()):
        fail_fn("review verdict missing required fields")
    verdict = candidate.get("verdict")
    summary = candidate.get("summary")
    findings = candidate.get("findings")
    blocking_count = candidate.get("blocking_count")
    reviewed_head_sha = candidate.get("reviewed_head_sha")
    if (
        not isinstance(verdict, str)
        or not verdict.strip()
        or not isinstance(summary, str)
        or not isinstance(findings, list)
        or (
            "prior_resolutions" in candidate
            and not isinstance(candidate["prior_resolutions"], dict)
        )
        or type(blocking_count) is not int
        or blocking_count < 0
        or not isinstance(reviewed_head_sha, str)
        or not reviewed_head_sha.strip()
    ):
        fail_fn("review verdict has invalid field types")
    return json.dumps(candidate, separators=(",", ":"), sort_keys=True)
