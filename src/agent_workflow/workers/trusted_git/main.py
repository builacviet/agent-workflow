"""Layer: Interfaces/CLI
Responsibility: Decode worker wire requests, invoke use cases and serialize receipts.
Dependencies: Typed worker contracts and explicit scoped Composition factories.
"""

from __future__ import annotations

import json
import math
import re
import sys
from dataclasses import asdict
from pathlib import Path

from agent_workflow.contracts.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.workers.trusted_git.application.contracts import (
    Missing,
    PrepareContext,
    PrepareRequest,
    PublishContext,
    PublishRequest,
)
from agent_workflow.workers.trusted_git.composition import (
    WorkerSettings,
    create_prepare,
    create_publish,
    worker_scope,
)

ROOT = Path("/workspace")


def _mapping(value: object) -> dict:
    if not isinstance(value, dict):
        raise RuntimeContractError("worker object required")
    return value


def _paths(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise RuntimeContractError("worker string list required")
    return tuple(value)


def decode_prepare(data: object) -> PrepareRequest:
    data = _mapping(data)
    context = _mapping(data.get("context"))
    request = PrepareRequest(
        PrepareContext(
            context.get("repository"), context.get("branch"), context.get("base_sha")
        ),
        data.get("input_sha"),
    )
    request.validate()
    return request


def decode_publish(data: object) -> PublishRequest:
    data = _mapping(data)
    prepared = decode_prepare(data)
    context = data["context"]
    request = PublishRequest(
        PublishContext(
            prepared.context.repository,
            prepared.context.branch,
            prepared.context.base_sha,
            context.get("task_id"),
            _paths(context.get("context_paths")),
            context.get("current_head_sha", Missing.VALUE),
            context.get("status", Missing.VALUE),
            context.get("completed_review_rounds", Missing.VALUE),
            context.get("title", Missing.VALUE),
        ),
        prepared.input_sha,
        _paths(data.get("write_paths")),
        data.get("handoff_path"),
        data.get("test_summary"),
    )
    request.validate()
    return request


def _settings(data: dict) -> WorkerSettings:
    ids = tuple(data.get(key) for key in ("app_id", "installation_id", "bot_id"))
    if any(type(value) is not int or value <= 0 for value in ids):
        raise RuntimeContractError("positive integer worker identities required")
    slug, deadline = data.get("app_slug"), data.get("deadline")
    if (
        not isinstance(slug, str)
        or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug)
        or len(slug) > 100
    ):
        raise RuntimeContractError("valid worker App slug required")
    if type(deadline) not in (int, float) or not math.isfinite(deadline):
        raise RuntimeContractError("finite worker deadline required")
    return WorkerSettings(ids[0], ids[1], slug, ids[2], deadline)


def _emit_stage_timings(
    phase: str,
    timings: dict[str, float],
    *,
    cache_hit: bool | None = None,
) -> None:
    if not timings:
        return
    payload: dict[str, object] = {
        "phase": phase,
        "substeps": dict(timings),
    }
    if cache_hit is not None:
        payload["cache_hit"] = cache_hit
    print(
        f"WFC_STAGE_TIMINGS: {json.dumps(payload, sort_keys=True)}",
        file=sys.stderr,
        flush=True,
    )


def main() -> None:
    phase = sys.argv[1] if len(sys.argv) == 2 else None
    if phase not in {"prepare", "publish"}:
        raise RuntimeContractError("unknown worker phase")
    data = _mapping(json.load(sys.stdin))
    request = decode_prepare(data) if phase == "prepare" else decode_publish(data)
    settings = _settings(data)
    with worker_scope(settings) as app:
        if phase == "prepare":
            use_case = create_prepare(app, ROOT)
            try:
                use_case.execute(request)
            finally:
                _emit_stage_timings(
                    "prepare",
                    getattr(use_case, "last_timings", {}),
                    cache_hit=getattr(use_case, "last_cache_hit", None),
                )
        else:
            use_case = create_publish(app, ROOT)
            try:
                result = use_case.execute(request)
                (ROOT / "result.json").write_text(json.dumps(asdict(result)))
            finally:
                _emit_stage_timings(
                    "publish",
                    getattr(use_case, "last_timings", {}),
                )


_SAFE_DIAGNOSTIC_EXCEPTIONS = (
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
_SAFE_DOMAIN_EXCEPTION_NAMES = frozenset({"DomainError", "BusinessRuleError"})
_GENERIC_FAILURE_MESSAGE = "worker failed; operator reconciliation required"
_MAX_DIAGNOSTIC_CHARS = 300


def _is_safe_diagnostic_exception(exc: Exception) -> bool:
    if isinstance(exc, _SAFE_DIAGNOSTIC_EXCEPTIONS):
        return True
    return any(
        cls.__module__
        in {"agent_workflow.contracts.exceptions", "agent_workflow.domain.exceptions"}
        and cls.__name__ in _SAFE_DOMAIN_EXCEPTION_NAMES
        for cls in type(exc).__mro__
    )


def _sanitize_diagnostic(text: str, max_chars: int = _MAX_DIAGNOSTIC_CHARS) -> str:
    """Redact credentials/tokens/PEMs and bound diagnostic output to one line."""
    text = re.sub(
        r"(?is)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
        "[REDACTED]",
        text,
    )
    text = re.sub(r"(?is)^.*?-----END [^-]*PRIVATE KEY-----", "[REDACTED]", text)
    text = re.sub(
        r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/@]*:[^\s/@]*@[^\s]+",
        "[REDACTED]",
        text,
    )
    text = re.sub(
        r"(?i)\b(bearer|basic)\s+[^\s,;]+",
        r"\1 [REDACTED]",
        text,
    )
    text = re.sub(
        r"\b(?:sk-(?:proj-)?[A-Za-z0-9_-]+|AIza[A-Za-z0-9_-]+|ya29\.[A-Za-z0-9._-]+|"
        r"gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|xox[baprs]-[A-Za-z0-9_-]+|"
        r"AKIA[A-Z0-9]{12,}|v1\.[A-Za-z0-9._-]+)",
        "[REDACTED]",
        text,
    )
    text = re.sub(
        r"(?i)\b[A-Za-z0-9_-]*(?:api[_-]?key|access[_-]?token|token|secret|password|credential|authorization)\s*[=:]\s*[^\s,;]+",
        "[REDACTED]",
        text,
    )
    text = " ".join(text.split())
    if len(text) > max_chars:
        return text[: max_chars - 3] + "..."
    return text


def _format_worker_error(exc: Exception) -> str:
    if _is_safe_diagnostic_exception(exc):
        detail = _sanitize_diagnostic(str(exc))
        if detail:
            return f"worker failed ({type(exc).__name__}): {detail}"
        return f"worker failed ({type(exc).__name__}); operator reconciliation required"
    return _GENERIC_FAILURE_MESSAGE


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(_format_worker_error(exc)) from None
