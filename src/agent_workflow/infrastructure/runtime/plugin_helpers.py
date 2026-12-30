"""Layer: Infrastructure
Responsibility: Shared runtime plugin helpers for model normalization, plan values, and receipt validation.
Dependencies: Application runtime DTOs, exceptions, and shared wire codec.
"""

import json
from collections.abc import Iterable

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.runtime.dtos import (
    RuntimeRequest,
    WorkerResult,
)
from agent_workflow.contracts.agent_runtime import (
    MAX_RESPONSE_CHARS,
    AgentSpec,
    decode_response,
)
from agent_workflow.infrastructure.runtime.failure_diagnostics import (
    sanitize_stderr_tail,
)

PLUGIN_RUNTIME_ENV = "WFC_PLUGIN_RUNTIME"
PLUGIN_MODEL_ENV = "WFC_PLUGIN_MODEL"
PLUGIN_EFFORT_ENV = "WFC_PLUGIN_EFFORT"


def normalize_allowed_models(
    allowed_models: Iterable[str], runtime_label: str
) -> tuple[str, ...]:
    """Validate and deduplicate configured model names for a runtime plugin."""
    if isinstance(allowed_models, (str, bytes)) or not isinstance(
        allowed_models, Iterable
    ):
        raise RuntimeAdmissionError(
            f"invalid allowed_models for {runtime_label} runtime"
        )
    models: list[str] = []
    seen: set[str] = set()
    for item in allowed_models:
        if not isinstance(item, str):
            raise RuntimeAdmissionError(
                f"invalid allowed_models for {runtime_label} runtime"
            )
        stripped = item.strip()
        if not stripped:
            raise RuntimeAdmissionError(
                f"invalid allowed_models for {runtime_label} runtime"
            )
        if stripped not in seen:
            seen.add(stripped)
            models.append(stripped)
    if not models:
        raise RuntimeAdmissionError(
            f"allowed_models for {runtime_label} runtime must be non-empty"
        )
    return tuple(models)


def build_approved_plan_values(
    runtime: str,
    models: Iterable[str],
    efforts: Iterable[str | None] = (),
) -> frozenset[tuple[str, str]]:
    """Build the frozen set of approved (env_key, env_value) pairs for a runtime."""
    pairs: set[tuple[str, str]] = {(PLUGIN_RUNTIME_ENV, runtime)}
    pairs.update((PLUGIN_MODEL_ENV, model) for model in models)
    pairs.update(
        (PLUGIN_EFFORT_ENV, effort) for effort in efforts if effort is not None
    )
    return frozenset(pairs)


_TELEMETRY_PREFIX = "WFC_TELEMETRY:"


def _strip_telemetry_lines(output_text: str) -> str:
    """Remove WFC_TELEMETRY stderr lines merged into combined container output."""
    lines = [
        line
        for line in output_text.splitlines()
        if not line.strip().startswith(_TELEMETRY_PREFIX)
    ]
    return "\n".join(lines)


def validate_worker_receipt(
    request: RuntimeRequest,
    output: bytes,
    declared_runtime_version: str,
    runtime_label: str,
) -> WorkerResult:
    """Decode and verify a worker receipt against the admitted request."""
    try:
        max_bytes = MAX_RESPONSE_CHARS * 4
        if not isinstance(output, bytes):
            raise ValueError(f"non-bytes output (type={type(output).__name__})")
        if len(output) > max_bytes:
            raise ValueError(f"invalid receipt size ({len(output)}>{max_bytes})")
        decoded = output.decode("utf-8")
        stripped = _strip_telemetry_lines(decoded)
        receipt_line = next(
            (line.strip() for line in reversed(stripped.splitlines()) if line.strip()),
            None,
        )
        if receipt_line is None:
            raise ValueError("receipt JSON line missing")
        try:
            parsed_receipt = json.loads(receipt_line)
        except (ValueError, TypeError):
            raise ValueError("last output line is not a receipt") from None
        if not isinstance(parsed_receipt, dict):
            raise ValueError("last output line is not a receipt")
        receipt = decode_response(receipt_line)
        expected_spec = AgentSpec(
            request.spec.runtime,
            request.spec.provider,
            request.spec.model,
            request.spec.effort,
        )
        mismatches: list[str] = []
        if receipt.dispatch_id != request.dispatch_id:
            mismatches.append("dispatch_id")
        if receipt.input_sha != request.input_sha:
            mismatches.append("input_sha")
        if receipt.spec != expected_spec:
            mismatches.append("spec")
        if receipt.declared_runtime_version != declared_runtime_version:
            mismatches.append("declared_runtime_version")
        if mismatches:
            raise ValueError(f"receipt differs from admission ({','.join(mismatches)})")
    except (ValueError, TypeError, RecursionError) as exc:
        detail = " ".join(str(exc).split())[:160]
        raw_len = len(output) if isinstance(output, bytes) else -1
        stripped_len = len(stripped) if "stripped" in locals() else -1
        meta = f"raw_bytes={raw_len} stripped_chars={stripped_len}"
        suffix = f": {detail} ({meta})" if detail else f" ({meta})"
        err = RuntimeContractError(f"invalid {runtime_label} receipt{suffix}")
        if isinstance(output, bytes) and output:
            excerpt = sanitize_stderr_tail(output, max_length=500)
            setattr(err, "container_output_excerpt", excerpt)
        raise err from None
    return WorkerResult(request, receipt.declared_runtime_version)
