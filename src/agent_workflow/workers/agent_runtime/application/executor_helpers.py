"""Layer: Application
Responsibility: Shared worker executor helpers for stderr sanitization, safe diagnostics and review verdict JSON extraction.
Dependencies: Standard library and canonical application exceptions.
"""

import json
import logging
import re
import sys
from collections.abc import Callable, Mapping
from typing import NoReturn

from agent_workflow.contracts.agent_runtime import (
    WORKER_RETRY_POLICIES,
    WorkerErrorCode,
)
from agent_workflow.contracts.exceptions import RuntimeExecutionError

PLUGIN_RUNTIME_ENV = "WFC_PLUGIN_RUNTIME"
PLUGIN_MODEL_ENV = "WFC_PLUGIN_MODEL"
PLUGIN_EFFORT_ENV = "WFC_PLUGIN_EFFORT"

_MAX_STDERR_CHARS = 500
_MAX_DIAGNOSTIC_CHARS = 590
_SECRET_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [^-]+-----.*?(?:-----END [^-]+-----|$)",
            re.IGNORECASE | re.DOTALL,
        ),
        "[REDACTED_PEM]",
    ),
    (
        re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:@]+):([^@\s]+)@"),
        r"\1[REDACTED]@",
    ),
    (re.compile(r"(?i)(bearer|basic)\s+[A-Za-z0-9._~+/=-]+"), r"\1 [REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bya29\.[0-9A-Za-z._-]+\b"), "[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]+\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]+\b"), "[REDACTED]"),
    (
        re.compile(
            r"(?i)([\"']?(?:api[_-]?key|apikey|access[_-]?key|private[_-]?key|"
            r"client[_-]?secret|webhook[_-]?secret|signing[_-]?secret|dsn|"
            r"token|secret|password|passwd)[\"']?\s*[=:]\s*)"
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

REVIEW_VERDICT_CONTRACT = (
    "Do NOT run any shell commands, file readers, or other tools; "
    "all review evidence is already provided inline below.\n\n"
    "Return ONLY a single valid JSON object matching ReviewVerdictPayload "
    "with keys: verdict, summary, findings, prior_resolutions, "
    "blocking_count, reviewed_head_sha. "
    "verdict must be APPROVED, CHANGES_REQUESTED, or ESCALATED. "
    "Each finding has finding_id, severity (low, minor, suggestion, medium, high, critical), "
    "acceptance_criterion, file_path, optional positive integer line, "
    "description, suggested_correction, and required_verification. "
    "prior_resolutions maps prior finding IDs to FIXED, NOT_FIXED, "
    "PARTIALLY_FIXED, or NOT_VERIFIED; use {} when there are none. "
    "blocking_count must be a non-negative integer. "
    "APPROVED may include low, minor, or suggestion findings only when blocking_count is 0; "
    "critical/high findings or blocking_count > 0 must not be APPROVED. "
    "reviewed_head_sha must be the exact reviewed HEAD."
)


def build_review_prompt(prompt: str, bundle_data: Mapping[str, object]) -> str:
    """Assemble the canonical read-only review prompt with inline JSON evidence."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("review prompt must be a non-blank string")
    if not isinstance(bundle_data, Mapping):
        raise ValueError("bundle_data must be a mapping")
    return (
        f"{prompt.strip()}\n\n"
        f"{REVIEW_VERDICT_CONTRACT}\n\n"
        f"Evidence bundle JSON:\n{json.dumps(bundle_data, sort_keys=True)}"
    )


def _sanitize_text(
    raw: object,
    *,
    max_chars: int,
    keep_tail: bool,
    keep_head_and_tail: bool = False,
) -> str:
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
        if keep_head_and_tail:
            marker = " ... "
            budget = max_chars - len(marker)
            head_len = budget // 2
            tail_len = budget - head_len
            cleaned = f"{cleaned[:head_len]}{marker}{cleaned[-tail_len:]}"
        elif keep_tail:
            cleaned = "..." + cleaned[-(max_chars - 3) :]
        else:
            cleaned = cleaned[: max_chars - 3] + "..."
    return cleaned


def sanitize_stderr(raw: object) -> str:
    """Normalize whitespace, redact secret patterns, and keep both head and tail."""
    return _sanitize_text(
        raw, max_chars=_MAX_STDERR_CHARS, keep_tail=True, keep_head_and_tail=True
    )


def sanitize_diagnostic(raw: object) -> str:
    """Normalize whitespace, redact secret patterns, and bound safe diagnostics."""
    return _sanitize_text(raw, max_chars=_MAX_DIAGNOSTIC_CHARS, keep_tail=False)


# Permanent failures take precedence when provider diagnostics contain multiple causes.
_CLI_ERROR_PATTERNS = (
    (
        WorkerErrorCode.AUTH_ERROR,
        r"permission denied|unauthorized|forbidden|authentication|invalid.api.key|\b(?:401|403)\b",
    ),
    (
        WorkerErrorCode.MODEL_NOT_FOUND,
        r"model_not_found|model[^\n]*(?:not found|does not exist)|unknown model",
    ),
    (
        WorkerErrorCode.INVALID_REQUEST,
        r"invalid_request|invalid request|bad request|\b400\b",
    ),
    (WorkerErrorCode.RATE_LIMIT, r"rate.?limit|resource_exhausted|\b429\b"),
    (
        WorkerErrorCode.UPSTREAM_UNAVAILABLE,
        r"server unavailable|service unavailable|bad gateway|gateway timeout|\b(?:502|503|504)\b",
    ),
    (
        WorkerErrorCode.NETWORK_TRANSIENT,
        r"fetch failed|econnreset|connection reset|connection refused|econnrefused|eai_again",
    ),
    (WorkerErrorCode.TIMEOUT, r"timed out|timeout|deadline.exceeded"),
)


def classify_cli_error(
    diagnostic: object, *, error_type: str | None = None
) -> WorkerErrorCode:
    """Classify shared Codex/Agy/Gemini failures once at the worker boundary."""
    if isinstance(diagnostic, bytes):
        diagnostic = diagnostic.decode("utf-8", errors="replace")
    if not isinstance(diagnostic, str):
        diagnostic = ""
    for code, pattern in _CLI_ERROR_PATTERNS:
        if error_type == "TimeoutExpired" and WORKER_RETRY_POLICIES[code].retryable:
            return WorkerErrorCode.TIMEOUT
        if re.search(pattern, diagnostic, flags=re.IGNORECASE):
            return code
    if error_type == "TimeoutExpired":
        return WorkerErrorCode.TIMEOUT
    return WorkerErrorCode.UNKNOWN


class SafeRuntimeExecutionError(RuntimeExecutionError):
    """RuntimeExecutionError carrying an explicitly sanitized, bounded diagnostic."""

    def __init__(
        self, message: str, *, error_code: WorkerErrorCode = WorkerErrorCode.UNKNOWN
    ) -> None:
        if not isinstance(error_code, WorkerErrorCode):
            raise ValueError("invalid worker error code")
        self.error_code = error_code
        self.retryable = WORKER_RETRY_POLICIES[error_code].retryable
        sanitized = sanitize_diagnostic(message)
        self.safe_message = sanitized
        super().__init__(sanitized or "agent runtime failed")


def fail_cli_execution(
    *,
    logger: logging.Logger,
    runtime_label: str,
    runtime_name: str,
    reason: str,
    dispatch_id: str | None = None,
    task_id: str | None = None,
    phase: str = "code",
    returncode: int | None = None,
    duration_ms: float | None = None,
    stderr_tail: str = "",
    error_type: str | None = None,
    error_code: WorkerErrorCode | None = None,
) -> NoReturn:
    """Log sanitized container_failed context, emit stderr diagnostic, and raise fail-closed."""
    if error_code is None:
        error_code = classify_cli_error(
            f"{reason} {stderr_tail}", error_type=error_type
        )
    safe_tail = sanitize_stderr(stderr_tail)
    rounded_duration = round(float(duration_ms), 1) if duration_ms is not None else None
    logger.error(
        "container_failed task_id=%s dispatch_id=%s phase=%s runtime=%s returncode=%s duration_ms=%s stderr_tail=%s",
        task_id or "unknown",
        dispatch_id or "unknown",
        phase,
        runtime_name,
        returncode,
        rounded_duration,
        safe_tail or "<empty>",
        extra={
            "event": "container_failed",
            "task_id": task_id,
            "dispatch_id": dispatch_id,
            "phase": phase,
            "runtime": runtime_name,
            "error_type": error_type,
            "returncode": returncode,
            "duration_ms": rounded_duration,
            "stderr_tail": safe_tail or None,
            "error_code": error_code.value,
            "retryable": WORKER_RETRY_POLICIES[error_code].retryable,
        },
    )
    message = f"{runtime_label} execution failed: {reason}"
    print(message, file=sys.stderr, flush=True)
    raise SafeRuntimeExecutionError(message, error_code=error_code) from None


def check_cli_subprocess_result(
    result: object,
    *,
    logger: logging.Logger,
    runtime_label: str,
    runtime_name: str,
    dispatch_id: str | None,
    phase: str,
    duration_ms: float,
) -> None:
    """Validate subprocess returncode and fail closed with redacted container_failed log."""
    returncode = getattr(result, "returncode", None)
    if type(returncode) is int and returncode == 0:
        return
    raw_stderr = getattr(result, "stderr", None)
    snippet = sanitize_stderr(raw_stderr)
    if type(returncode) is not int:
        reason = f"invalid returncode ({type(returncode).__name__})"
        logged_rc: int | None = None
        error_type = "InvalidReturnCode"
    else:
        reason = f"exit code {returncode}"
        logged_rc = returncode
        error_type = "CalledProcessError"
    if snippet:
        reason = f"{reason} (stderr: {snippet})"
    fail_cli_execution(
        logger=logger,
        runtime_label=runtime_label,
        runtime_name=runtime_name,
        reason=reason,
        dispatch_id=dispatch_id,
        phase=phase,
        returncode=logged_rc,
        duration_ms=duration_ms,
        stderr_tail=snippet,
        error_type=error_type,
        error_code=(
            classify_cli_error(raw_stderr)
            if type(returncode) is int
            else WorkerErrorCode.UNKNOWN
        ),
    )


def handle_cli_subprocess_timeout(
    exc: BaseException,
    *,
    logger: logging.Logger,
    runtime_label: str,
    runtime_name: str,
    dispatch_id: str | None,
    phase: str,
    duration_ms: float,
) -> NoReturn:
    """Fail closed on CLI subprocess timeout with redacted container_failed log."""
    snippet = sanitize_stderr(getattr(exc, "stderr", None))
    timeout_val = getattr(exc, "timeout", "?")
    reason = f"timed out after {timeout_val}s"
    if snippet:
        reason = f"{reason} (stderr: {snippet})"
    fail_cli_execution(
        logger=logger,
        runtime_label=runtime_label,
        runtime_name=runtime_name,
        reason=reason,
        dispatch_id=dispatch_id,
        phase=phase,
        returncode=124,
        duration_ms=duration_ms,
        stderr_tail=snippet,
        error_type="TimeoutExpired",
        error_code=classify_cli_error(
            getattr(exc, "stderr", None), error_type="TimeoutExpired"
        ),
    )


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
