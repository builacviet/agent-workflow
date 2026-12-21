"""Layer: Application
Responsibility: Extract and sanitize concise CI failure summaries (<= 500 chars, no secrets).
Dependencies: Application CI contracts, notification text sanitizer, standard library.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence

from agent_workflow.application.ci.dtos import CiRequest
from agent_workflow.application.ci.ports import ICiChecksReader
from agent_workflow.application.notifications import sanitize_notification_text

MAX_CI_FAILURE_SUMMARY_LENGTH = 500

_PEM_PATTERN = re.compile(
    r"-----BEGIN [^-]+-----.*?(?:-----END [^-]+-----|$)",
    re.IGNORECASE | re.DOTALL,
)
_DSN_CREDENTIAL_PATTERN = re.compile(
    r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:@]+):([^@\s]+)@"
)
_AUTH_SCHEME_PATTERN = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/]+=*")
_TOKEN_PREFIX_PATTERN = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]+|"
    r"xox[baprs]-[A-Za-z0-9-]+|AIza[0-9A-Za-z_-]+|ya29\.[A-Za-z0-9._-]+)\b"
)
_KV_SECRET_PATTERN = re.compile(
    r"(?i)(?P<kq>[\"']?)\b"
    r"(?P<key>password|passwd|secret|token|api[_-]?key|apikey|access[_-]?key|"
    r"private[_-]?key|client[_-]?secret|dsn)"
    r"\b(?P=kq)\s*(?P<sep>[:=])\s*"
    r"(?P<val>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|"
    r"\"(?:\\.|[^\"\\\r\n])*|'(?:\\.|[^'\\\r\n])*|[^\s,;}\]]+)"
)


def sanitize_ci_failure_summary(
    raw: str,
    *,
    max_length: int = MAX_CI_FAILURE_SUMMARY_LENGTH,
) -> str:
    """Redact credentials/secrets, strip control chars, and bound to <= max_length."""
    if not isinstance(raw, str):
        return ""
    redacted = _PEM_PATTERN.sub("[REDACTED_PEM]", raw)
    redacted = _DSN_CREDENTIAL_PATTERN.sub(r"\1[REDACTED]@", redacted)
    redacted = _AUTH_SCHEME_PATTERN.sub(r"\1 [REDACTED]", redacted)
    redacted = _TOKEN_PREFIX_PATTERN.sub("[REDACTED_TOKEN]", redacted)
    redacted = _KV_SECRET_PATTERN.sub(r"\g<kq>\g<key>\g<kq>\g<sep>[REDACTED]", redacted)
    return sanitize_notification_text(redacted, max_length=max_length)


def _extract_run_detail(run: Mapping) -> str:
    parts: list[str] = []
    failed_steps = run.get("failed_steps")
    if isinstance(failed_steps, Sequence) and not isinstance(
        failed_steps, (str, bytes)
    ):
        steps = [s.strip() for s in failed_steps if isinstance(s, str) and s.strip()]
        if steps:
            parts.append(f"steps: {', '.join(steps)}")
    output = run.get("output")
    if isinstance(output, Mapping):
        for key in ("title", "summary", "text"):
            val = output.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
    return " - ".join(parts)


_FAILURE_CONCLUSIONS: frozenset[str] = frozenset({"failure", "cancelled", "timed_out"})


def extract_ci_failure_summary(
    check_runs: Sequence[Mapping],
    *,
    check_name: str,
    check_names: Collection[str] | None = None,
    check_app_slug: str = "github-actions",
    max_length: int = MAX_CI_FAILURE_SUMMARY_LENGTH,
) -> str:
    """Build a bounded, sanitized failure summary from failed GitHub check runs."""
    target_names = (
        frozenset(check_names) if check_names is not None else frozenset({check_name})
    )
    failed = [
        run
        for run in check_runs
        if isinstance(run, Mapping)
        and run.get("name") in target_names
        and run.get("conclusion") in _FAILURE_CONCLUSIONS
        and (
            not isinstance(run.get("app"), Mapping)
            or run["app"].get("slug") in (None, check_app_slug)
        )
    ]
    if not failed:
        return sanitize_ci_failure_summary(
            f"CI check '{check_name}' failed", max_length=max_length
        )

    latest = max(
        failed,
        key=lambda r: (
            str(r.get("completed_at") or ""),
            int(r["id"]) if type(r.get("id")) is int else 0,
        ),
    )
    failed_name = (
        latest["name"]
        if isinstance(latest.get("name"), str) and latest["name"].strip()
        else check_name
    )
    detail = _extract_run_detail(latest)
    base = f"CI check '{failed_name}' failed"
    raw = f"{base}: {detail}" if detail else base
    return sanitize_ci_failure_summary(raw, max_length=max_length)


def extract_failure_summary_for_check(
    checks: ICiChecksReader,
    request: CiRequest,
    *,
    reason: str,
    check_names: Collection[str] | None = None,
    max_length: int = MAX_CI_FAILURE_SUMMARY_LENGTH,
) -> str:
    """Safely fetch check-run details and return a sanitized failure summary."""
    try:
        result = checks.list_check_runs(request.repository, request.expected_head_sha)
        if isinstance(result, Mapping) and isinstance(result.get("check_runs"), list):
            return extract_ci_failure_summary(
                result["check_runs"],
                check_name=request.check_name,
                check_names=check_names,
                check_app_slug=request.check_app_slug,
                max_length=max_length,
            )
    except (OSError, TimeoutError, KeyError, ValueError, TypeError, AttributeError):
        pass
    return sanitize_ci_failure_summary(
        f"CI check '{request.check_name}' failed (reason: {reason})",
        max_length=max_length,
    )
