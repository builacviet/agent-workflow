"""Layer: Infrastructure
Responsibility: Plan admitted Codex requests and validate typed worker receipts.
Dependencies: Application runtime DTOs and shared wire codec.
"""

from collections.abc import Iterable
from dataclasses import replace

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.runtime.dtos import (
    RuntimeManifest,
    RuntimePlan,
    RuntimeRequest,
    WorkerResult,
)
from agent_workflow.contracts.agent_runtime import (
    MAX_RESPONSE_CHARS,
    AgentSpec,
    decode_response,
)

CODEX_SUPPORTED_EFFORTS: tuple[str | None, ...] = (
    None,
    "low",
    "medium",
    "high",
    "xhigh",
)


def _normalize_allowed_models(allowed_models: Iterable[str]) -> tuple[str, ...]:
    if isinstance(allowed_models, (str, bytes)) or not isinstance(
        allowed_models, Iterable
    ):
        raise RuntimeAdmissionError("invalid allowed_models for Codex runtime")
    models: list[str] = []
    seen: set[str] = set()
    for item in allowed_models:
        if not isinstance(item, str):
            raise RuntimeAdmissionError("invalid allowed_models for Codex runtime")
        stripped = item.strip()
        if not stripped:
            raise RuntimeAdmissionError("invalid allowed_models for Codex runtime")
        if stripped not in seen:
            seen.add(stripped)
            models.append(stripped)
    if not models:
        raise RuntimeAdmissionError(
            "allowed_models for Codex runtime must be non-empty"
        )
    return tuple(models)


class CodexCLIPlugin:
    """Use the Codex entrypoint in the independently pinned Agent Runtime image."""

    default_provider = "openai"
    manifest = RuntimeManifest(
        runtime="codex",
        declared_runtime_version="0.161.0",
        # Pinned CLI catalog snapshot in docs/tasks/V1-01.md.
        supported_combinations=frozenset(
            ("openai", model, effort)
            for model in (
                "gpt-6.1-sol",
                "gpt-6-astra",
                "gpt-6-sol",
                "gpt-6-luna",
                "gpt-5.6-sol",
                "gpt-5.6-terra",
                "gpt-5.6-luna",
                "gpt-5.5",
            )
            for effort in CODEX_SUPPORTED_EFFORTS
        ),
        capabilities=frozenset({"workspace-read", "workspace-write"}),
        approved_plan_env=frozenset({"WFC_CODEX_MODEL", "WFC_PLUGIN_EFFORT"}),
    )

    def __init__(
        self,
        approved_image_id: str | None = None,
        *,
        allowed_models: Iterable[str] | None = None,
    ) -> None:
        if allowed_models is None:
            self.manifest = replace(
                type(self).manifest, approved_image_id=approved_image_id
            )
            return
        models = _normalize_allowed_models(allowed_models)
        supported_combinations = frozenset(
            ("openai", model, effort)
            for model in models
            for effort in CODEX_SUPPORTED_EFFORTS
        )
        self.manifest = replace(
            type(self).manifest,
            approved_image_id=approved_image_id,
            supported_combinations=supported_combinations,
        )

    def plan(self, request: RuntimeRequest) -> RuntimePlan:
        env_pairs: list[tuple[str, str]] = [("WFC_CODEX_MODEL", request.spec.model)]
        if request.spec.effort is not None:
            env_pairs.append(("WFC_PLUGIN_EFFORT", request.spec.effort))
        return RuntimePlan(("code",), tuple(env_pairs))

    def result(self, request: RuntimeRequest, output: bytes) -> WorkerResult:
        try:
            if not isinstance(output, bytes) or len(output) > MAX_RESPONSE_CHARS * 4:
                raise ValueError("invalid receipt size")
            receipt = decode_response(output.decode("utf-8"))
            if (
                receipt.dispatch_id != request.dispatch_id
                or receipt.input_sha != request.input_sha
                or receipt.spec
                != AgentSpec(
                    request.spec.runtime,
                    request.spec.provider,
                    request.spec.model,
                    request.spec.effort,
                )
                or receipt.declared_runtime_version
                != self.manifest.declared_runtime_version
            ):
                raise ValueError("receipt differs from admission")
        except (ValueError, TypeError, RecursionError):
            raise RuntimeContractError("invalid Codex receipt") from None
        return WorkerResult(request, receipt.declared_runtime_version)
