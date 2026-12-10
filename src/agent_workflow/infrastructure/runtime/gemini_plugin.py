"""Layer: Infrastructure
Responsibility: Plan admitted Gemini requests and validate typed worker receipts.
Dependencies: Application runtime DTOs and shared wire codec.
"""

from dataclasses import replace

from agent_workflow.application.exceptions import RuntimeContractError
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

GEMINI_CLI_VERSION = "0.73.0"
PLUGIN_RUNTIME_ENV = "WFC_PLUGIN_RUNTIME"
PLUGIN_MODEL_ENV = "WFC_PLUGIN_MODEL"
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
        approved_plan_values=frozenset(
            {(PLUGIN_RUNTIME_ENV, "gemini")}
            | {(PLUGIN_MODEL_ENV, model) for model in GEMINI_SUPPORTED_MODELS}
        ),
    )

    def __init__(self, approved_image_id: str | None = None) -> None:
        self.manifest = replace(
            type(self).manifest, approved_image_id=approved_image_id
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
            raise RuntimeContractError("invalid Gemini receipt") from None
        return WorkerResult(request, receipt.declared_runtime_version)
