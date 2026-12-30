"""Layer: Infrastructure
Responsibility: Plan admitted Antigravity CLI requests and validate typed worker receipts.
Dependencies: Application runtime DTOs and shared plugin helpers.
"""

from collections.abc import Iterable
from dataclasses import replace

from agent_workflow.application.exceptions import RuntimeAdmissionError
from agent_workflow.application.runtime.dtos import (
    RuntimeManifest,
    RuntimePlan,
    RuntimeRequest,
    WorkerResult,
)
from agent_workflow.infrastructure.runtime.plugin_helpers import (
    PLUGIN_EFFORT_ENV,
    PLUGIN_MODEL_ENV,
    PLUGIN_RUNTIME_ENV,
    build_approved_plan_values,
    normalize_allowed_models,
    validate_worker_receipt,
)

AGY_CLI_VERSION = "1.5.28"
AGY_SUPPORTED_MODELS = (
    "gemini-4-hydrogen",
    "gemini-4-helium",
    "gemini-4-neon",
    "gemini-4-carbon",
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "gemini-4-argon-high",
    "gemini-4-argon-medium",
    "gemini-4-argon-low",
    "gemini-3.8-flash-high",
    "gemini-3.8-flash-medium",
    "gemini-3.8-flash-low",
)
AGY_EFFORT_LEVELS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
AGY_SUPPORTED_EFFORTS: tuple[str | None, ...] = (None, *AGY_EFFORT_LEVELS)


def _model_effort_suffix(model: str) -> str | None:
    for level in AGY_EFFORT_LEVELS:
        if model.endswith(f"-{level}"):
            return level
    return None


def _validate_model_effort_pair(model: str, effort: str | None) -> None:
    suffix = _model_effort_suffix(model)
    if suffix is not None and effort is not None and suffix != effort:
        raise RuntimeAdmissionError(
            f"contradictory Agy model/effort combination: model={model!r} effort={effort!r}"
        )


def _build_supported_combinations(
    models: Iterable[str],
) -> frozenset[tuple[str, str, str | None]]:
    return frozenset(
        ("google", model, effort)
        for model in models
        for effort in AGY_SUPPORTED_EFFORTS
        if (suffix := _model_effort_suffix(model)) is None
        or effort is None
        or suffix == effort
    )


class AgyCLIPlugin:
    """Use the Antigravity CLI entrypoint in the independently pinned Agy Runtime image."""

    default_provider = "google"
    manifest = RuntimeManifest(
        runtime="agy",
        declared_runtime_version=AGY_CLI_VERSION,
        supported_combinations=_build_supported_combinations(AGY_SUPPORTED_MODELS),
        capabilities=frozenset({"workspace-read", "workspace-write"}),
        approved_plan_env=frozenset(
            {PLUGIN_RUNTIME_ENV, PLUGIN_MODEL_ENV, PLUGIN_EFFORT_ENV}
        ),
        approved_plan_values=build_approved_plan_values(
            "agy", AGY_SUPPORTED_MODELS, AGY_SUPPORTED_EFFORTS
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
        models = normalize_allowed_models(allowed_models, "Agy")
        supported_combinations = _build_supported_combinations(models)
        approved_plan_values = build_approved_plan_values(
            "agy", models, AGY_SUPPORTED_EFFORTS
        )
        self.manifest = replace(
            type(self).manifest,
            approved_image_id=approved_image_id,
            supported_combinations=supported_combinations,
            approved_plan_values=approved_plan_values,
        )

    def plan(self, request: RuntimeRequest) -> RuntimePlan:
        _validate_model_effort_pair(request.spec.model, request.spec.effort)
        env_pairs: list[tuple[str, str]] = [
            (PLUGIN_RUNTIME_ENV, "agy"),
            (PLUGIN_MODEL_ENV, request.spec.model),
        ]
        if request.spec.effort is not None:
            env_pairs.append((PLUGIN_EFFORT_ENV, request.spec.effort))
        return RuntimePlan(("code",), tuple(env_pairs))

    def result(self, request: RuntimeRequest, output: bytes) -> WorkerResult:
        return validate_worker_receipt(
            request,
            output,
            self.manifest.declared_runtime_version,
            "Agy",
        )
