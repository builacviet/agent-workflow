"""Layer: Infrastructure
Responsibility: Plan admitted Codex requests and validate typed worker receipts.
Dependencies: Application runtime DTOs and shared plugin helpers.
"""

from collections.abc import Iterable
from dataclasses import replace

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

CODEX_SUPPORTED_MODELS = (
    "gpt-6.3-astra",
    "gpt-6.2-sol",
    "gpt-6.1-terra",
    "gpt-6.1-sol",
    "gpt-6-astra",
    "gpt-6-sol",
    "gpt-6-luna",
    "gpt-5.6-sol",
    "gpt-5.6-terra",
    "gpt-5.6-luna",
    "gpt-5.5",
)
CODEX_SUPPORTED_EFFORTS: tuple[str | None, ...] = (
    None,
    "low",
    "medium",
    "high",
    "xhigh",
)


class CodexCLIPlugin:
    """Use the Codex entrypoint in the independently pinned Codex Runtime image."""

    default_provider = "openai"
    manifest = RuntimeManifest(
        runtime="codex",
        declared_runtime_version="0.161.0",
        # Pinned CLI catalog snapshot in docs/tasks/V1-01.md.
        supported_combinations=frozenset(
            ("openai", model, effort)
            for model in CODEX_SUPPORTED_MODELS
            for effort in CODEX_SUPPORTED_EFFORTS
        ),
        capabilities=frozenset({"workspace-read", "workspace-write"}),
        approved_plan_env=frozenset(
            {PLUGIN_RUNTIME_ENV, PLUGIN_MODEL_ENV, PLUGIN_EFFORT_ENV}
        ),
        approved_plan_values=build_approved_plan_values(
            "codex", CODEX_SUPPORTED_MODELS, CODEX_SUPPORTED_EFFORTS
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
        models = normalize_allowed_models(allowed_models, "Codex")
        supported_combinations = frozenset(
            ("openai", model, effort)
            for model in models
            for effort in CODEX_SUPPORTED_EFFORTS
        )
        approved_plan_values = build_approved_plan_values(
            "codex", models, CODEX_SUPPORTED_EFFORTS
        )
        self.manifest = replace(
            type(self).manifest,
            approved_image_id=approved_image_id,
            supported_combinations=supported_combinations,
            approved_plan_values=approved_plan_values,
        )

    def plan(self, request: RuntimeRequest) -> RuntimePlan:
        env_pairs: list[tuple[str, str]] = [
            (PLUGIN_RUNTIME_ENV, "codex"),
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
            "Codex",
        )
