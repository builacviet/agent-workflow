"""Layer: Infrastructure
Responsibility: Plan admitted Gemini requests and validate typed worker receipts.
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
    PLUGIN_MODEL_ENV,
    PLUGIN_RUNTIME_ENV,
    build_approved_plan_values,
    normalize_allowed_models,
    validate_worker_receipt,
)

GEMINI_CLI_VERSION = "0.73.0"
GEMINI_SUPPORTED_MODELS = (
    "gemini-2.5-pro",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
)


class GeminiCLIPlugin:
    """Use the Gemini CLI entrypoint in the independently pinned Gemini Runtime image."""

    default_provider = "google"
    manifest = RuntimeManifest(
        runtime="gemini",
        declared_runtime_version=GEMINI_CLI_VERSION,
        supported_combinations=frozenset(
            ("google", model, None) for model in GEMINI_SUPPORTED_MODELS
        ),
        capabilities=frozenset({"workspace-read", "workspace-write"}),
        approved_plan_env=frozenset({PLUGIN_RUNTIME_ENV, PLUGIN_MODEL_ENV}),
        approved_plan_values=build_approved_plan_values(
            "gemini", GEMINI_SUPPORTED_MODELS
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
        models = normalize_allowed_models(allowed_models, "Gemini")
        supported_combinations = frozenset(("google", model, None) for model in models)
        approved_plan_values = build_approved_plan_values("gemini", models)
        self.manifest = replace(
            type(self).manifest,
            approved_image_id=approved_image_id,
            supported_combinations=supported_combinations,
            approved_plan_values=approved_plan_values,
        )

    def plan(self, request: RuntimeRequest) -> RuntimePlan:
        return RuntimePlan(
            ("code",),
            (
                (PLUGIN_RUNTIME_ENV, "gemini"),
                (PLUGIN_MODEL_ENV, request.spec.model),
            ),
        )

    def result(self, request: RuntimeRequest, output: bytes) -> WorkerResult:
        return validate_worker_receipt(
            request,
            output,
            self.manifest.declared_runtime_version,
            "Gemini",
        )
