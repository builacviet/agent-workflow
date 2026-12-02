"""Layer: Infrastructure
Responsibility: Plan admitted Codex requests and validate typed worker receipts.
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


class CodexCLIPlugin:
    """Use the Codex entrypoint in the independently pinned Agent Runtime image."""

    default_provider = "openai"
    manifest = RuntimeManifest(
        runtime="codex",
        declared_runtime_version="0.161.0",
        # Pinned CLI catalog snapshot in docs/tasks/V1-01.md. The
        # built-in executor leaves effort to Codex and cannot request an explicit value.
        supported_combinations=frozenset(
            ("openai", model, None)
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
        ),
        capabilities=frozenset({"workspace-read", "workspace-write"}),
        approved_plan_env=frozenset({"WFC_CODEX_MODEL"}),
    )

    def __init__(self, approved_image_id: str | None = None) -> None:
        self.manifest = replace(
            type(self).manifest, approved_image_id=approved_image_id
        )

    def plan(self, request: RuntimeRequest) -> RuntimePlan:
        return RuntimePlan(("code",), (("WFC_CODEX_MODEL", request.spec.model),))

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
