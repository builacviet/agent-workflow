"""Layer: Infrastructure
Responsibility: Plan admitted Antigravity CLI requests and validate typed worker receipts.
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

AGY_CLI_VERSION = "1.5.28"
PLUGIN_RUNTIME_ENV = "WFC_PLUGIN_RUNTIME"
PLUGIN_MODEL_ENV = "WFC_PLUGIN_MODEL"
PLUGIN_EFFORT_ENV = "WFC_PLUGIN_EFFORT"
AGY_SUPPORTED_MODELS = (
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-4-argon-high",
    "gemini-4-argon-medium",
    "gemini-4-argon-low",
    "gemini-3.8-flash-high",
    "gemini-3.8-flash-medium",
    "gemini-3.8-flash-low",
)
AGY_SUPPORTED_EFFORTS: tuple[str | None, ...] = (None, "low", "medium", "high")


def _normalize_allowed_models(allowed_models: Iterable[str]) -> tuple[str, ...]:
    if isinstance(allowed_models, (str, bytes)) or not isinstance(
        allowed_models, Iterable
    ):
        raise RuntimeAdmissionError("invalid allowed_models for Agy runtime")
    models: list[str] = []
    seen: set[str] = set()
    for item in allowed_models:
        if not isinstance(item, str):
            raise RuntimeAdmissionError("invalid allowed_models for Agy runtime")
        stripped = item.strip()
        if not stripped:
            raise RuntimeAdmissionError("invalid allowed_models for Agy runtime")
        if stripped not in seen:
            seen.add(stripped)
            models.append(stripped)
    if not models:
        raise RuntimeAdmissionError("allowed_models for Agy runtime must be non-empty")
    return tuple(models)


class AgyCLIPlugin:
    """Use the Antigravity CLI entrypoint in the independently pinned Agy Runtime image."""

    default_provider = "google"
    manifest = RuntimeManifest(
        runtime="agy",
        declared_runtime_version=AGY_CLI_VERSION,
        supported_combinations=frozenset(
            ("google", model, effort)
            for model in AGY_SUPPORTED_MODELS
            for effort in AGY_SUPPORTED_EFFORTS
        ),
        capabilities=frozenset({"workspace-read", "workspace-write"}),
        approved_plan_env=frozenset(
            {PLUGIN_RUNTIME_ENV, PLUGIN_MODEL_ENV, PLUGIN_EFFORT_ENV}
        ),
        approved_plan_values=frozenset(
            {(PLUGIN_RUNTIME_ENV, "agy")}
            | {(PLUGIN_MODEL_ENV, model) for model in AGY_SUPPORTED_MODELS}
            | {
                (PLUGIN_EFFORT_ENV, effort)
                for effort in AGY_SUPPORTED_EFFORTS
                if effort is not None
            }
        ),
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
            ("google", model, effort)
            for model in models
            for effort in AGY_SUPPORTED_EFFORTS
        )
        approved_plan_values = frozenset(
            {(PLUGIN_RUNTIME_ENV, "agy")}
            | {(PLUGIN_MODEL_ENV, model) for model in models}
            | {
                (PLUGIN_EFFORT_ENV, effort)
                for effort in AGY_SUPPORTED_EFFORTS
                if effort is not None
            }
        )
        self.manifest = replace(
            type(self).manifest,
            approved_image_id=approved_image_id,
            supported_combinations=supported_combinations,
            approved_plan_values=approved_plan_values,
        )

    def plan(self, request: RuntimeRequest) -> RuntimePlan:
        env_pairs: list[tuple[str, str]] = [
            (PLUGIN_RUNTIME_ENV, "agy"),
            (PLUGIN_MODEL_ENV, request.spec.model),
        ]
        if request.spec.effort is not None:
            env_pairs.append((PLUGIN_EFFORT_ENV, request.spec.effort))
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
            raise RuntimeContractError("invalid Agy receipt") from None
        return WorkerResult(request, receipt.declared_runtime_version)
