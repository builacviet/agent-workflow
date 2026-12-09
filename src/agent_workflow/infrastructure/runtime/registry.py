"""Layer: Infrastructure
Responsibility: Register runtime adapters and validate plans and launch evidence.
Dependencies: Application runtime contracts and the built-in Codex adapter.
"""

import json
from collections.abc import Mapping
from dataclasses import replace

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.runtime.dtos import (
    RuntimeManifest,
    RuntimePlan,
    RuntimeRequest,
    RuntimeSpec,
    WorkerResult,
)
from agent_workflow.application.runtime.ports import IAgentRuntimePlugin
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
)
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.task.backlog import validate_phase_assignments
from agent_workflow.infrastructure.config.controller_settings import AgentSettings
from agent_workflow.infrastructure.config.resolved_controller import WorkerSettings
from agent_workflow.infrastructure.runtime.codex_plugin import CodexCLIPlugin


def runtime_spec_from_config(config: WorkerSettings) -> RuntimeSpec:
    """Resolve the current operator selection without executing an adapter."""
    return RuntimeSpec(config.runtime, config.provider, config.model, config.effort)


def resolve_task_runtime_spec(
    config: WorkerSettings,
    agents: tuple[AgentSettings, ...],
    assignment: CoderAssignmentOutput,
) -> RuntimeSpec:
    """Resolve dev.code phase_assignments from persisted task metadata against YAML agents."""
    try:
        metadata = json.loads(assignment.context.task.spec_json)
    except (TypeError, ValueError):
        raise RuntimeAdmissionError("invalid persisted task metadata") from None
    if not isinstance(metadata, Mapping):
        raise RuntimeAdmissionError("invalid persisted task metadata")
    raw_assignments = metadata.get("phase_assignments")
    if raw_assignments is None:
        return runtime_spec_from_config(config)
    if not isinstance(raw_assignments, Mapping):
        raise RuntimeAdmissionError("invalid phase_assignments in task metadata")
    raw_dev_code = raw_assignments.get("dev.code")
    if raw_dev_code is None:
        return runtime_spec_from_config(config)
    try:
        validated = validate_phase_assignments({"dev.code": raw_dev_code})
    except BusinessRuleError:
        raise RuntimeAdmissionError("invalid dev.code phase assignment") from None
    phase_assignment = validated["dev.code"]
    catalog = {agent.id: agent for agent in agents}
    agent = catalog.get(phase_assignment.agent)
    if agent is None:
        raise RuntimeAdmissionError("unknown agent in phase_assignments")
    if agent.enabled is not True:
        raise RuntimeAdmissionError("disabled agent in phase_assignments")
    provider = (
        phase_assignment.provider
        if phase_assignment.provider is not None
        else agent.provider
    )
    if agent.allowed_providers is not None:
        if provider not in agent.allowed_providers:
            raise RuntimeAdmissionError("provider override not in allowed_providers")
    elif provider != agent.provider:
        raise RuntimeAdmissionError("provider override not permitted")
    model = (
        phase_assignment.model
        if phase_assignment.model is not None
        else agent.resolved_model
    )
    if agent.allowed_models is not None:
        if model not in agent.allowed_models:
            raise RuntimeAdmissionError("model override not in allowed_models")
    elif model != agent.resolved_model:
        raise RuntimeAdmissionError("model override not permitted")
    effort = (
        phase_assignment.effort
        if phase_assignment.effort is not None
        else agent.resolved_effort
    )
    return RuntimeSpec(agent.runtime, provider, model, effort)


def spec_allowed_by_agents(
    config: WorkerSettings,
    spec: RuntimeSpec,
    agents: tuple[AgentSettings, ...],
) -> bool:
    """Return True if spec matches default config or an enabled YAML catalog agent."""
    if spec == runtime_spec_from_config(config):
        return True
    for agent in agents:
        if agent.enabled is not True or agent.runtime != spec.runtime:
            continue
        provider_ok = (
            spec.provider in agent.allowed_providers
            if agent.allowed_providers is not None
            else spec.provider == agent.provider
        )
        model_ok = (
            spec.model in agent.allowed_models
            if agent.allowed_models is not None
            else spec.model == agent.resolved_model
        )
        if provider_ok and model_ok:
            return True
    return False


class RuntimeRegistry:
    def __init__(self, plugins: tuple[IAgentRuntimePlugin, ...]) -> None:
        self._plugins: dict[str, tuple[RuntimeManifest, IAgentRuntimePlugin]] = {}
        for plugin in plugins:
            manifest = getattr(plugin, "manifest", None)
            if not isinstance(manifest, RuntimeManifest) or manifest.api_version != 1:
                raise RuntimeAdmissionError("unsupported runtime plugin interface")
            if manifest.runtime in self._plugins:
                raise RuntimeAdmissionError("duplicate runtime registration")
            builtin_codex = (
                manifest.runtime == "codex" and type(plugin) is CodexCLIPlugin
            )
            if manifest.runtime == "codex" and not builtin_codex:
                raise RuntimeAdmissionError("reserved built-in Codex runtime")
            if manifest.approved_image_id is None:
                raise RuntimeAdmissionError("approved runtime image ID required")
            self._plugins[manifest.runtime] = (manifest, plugin)

    def _resolve(
        self, request: RuntimeRequest
    ) -> tuple[RuntimeManifest, IAgentRuntimePlugin]:
        if not isinstance(request, RuntimeRequest):
            raise RuntimeAdmissionError("invalid runtime request")
        return self._resolve_selection(
            request.spec,
            role=request.role,
            phase=request.phase,
            required_capabilities=request.required_capabilities,
        )

    def validate_selection(
        self,
        spec: RuntimeSpec,
        *,
        role: str,
        phase: str,
        required_capabilities: frozenset[str],
    ) -> None:
        """Check admission without creating a dispatch or invoking an adapter."""
        self._resolve_selection(
            spec, role=role, phase=phase, required_capabilities=required_capabilities
        )

    def _resolve_selection(
        self,
        spec: RuntimeSpec,
        *,
        role: str,
        phase: str,
        required_capabilities: frozenset[str],
    ) -> tuple[RuntimeManifest, IAgentRuntimePlugin]:
        if not isinstance(spec, RuntimeSpec):
            raise RuntimeAdmissionError("invalid runtime selection")
        if (role, phase) != ("dev", "code"):
            raise RuntimeAdmissionError("runtime plugins require the Dev code phase")
        registration = self._plugins.get(spec.runtime)
        if registration is None:
            raise RuntimeAdmissionError("unsupported runtime")
        manifest, _ = registration
        if (
            spec.provider,
            spec.model,
            spec.effort,
        ) not in manifest.supported_combinations:
            raise RuntimeAdmissionError("unsupported runtime provider, model or effort")
        if not required_capabilities <= manifest.capabilities:
            raise RuntimeAdmissionError("unsupported runtime capability")
        return registration

    def approved_image_id(self, request: RuntimeRequest) -> str | None:
        manifest, _ = self._resolve(request)
        return manifest.approved_image_id

    def plan(self, request: RuntimeRequest) -> RuntimePlan:
        manifest, plugin = self._resolve(request)
        plan = plugin.plan(request)
        if not isinstance(plan, RuntimePlan):
            raise RuntimeContractError("invalid runtime plan")
        if any(key not in manifest.approved_plan_env for key, _ in plan.env):
            raise RuntimeContractError("runtime environment is not explicitly approved")
        # Custom adapters may supply only explicitly approved nonsecret literals.
        if type(plugin) is CodexCLIPlugin:
            approved = {("WFC_CODEX_MODEL", request.spec.model)}
        else:
            approved = manifest.approved_plan_values
        if any(pair not in approved for pair in plan.env):
            raise RuntimeContractError(
                "runtime environment value is not explicitly approved"
            )
        return plan

    def result(
        self,
        request: RuntimeRequest,
        output: bytes,
        *,
        observed_image_id: str | None = None,
    ) -> WorkerResult:
        """Bind launch evidence from the trusted runner after a zero exit code."""
        _, plugin = self._resolve(request)
        if not isinstance(output, bytes):
            raise RuntimeContractError("invalid runtime output")
        result = plugin.result(request, output)
        if type(result) is not WorkerResult:
            raise RuntimeContractError("invalid runtime result or provenance")
        if result.observed_image_id is not None:
            raise RuntimeContractError("runtime adapter cannot attest the launch image")
        result = replace(result, observed_image_id=observed_image_id)
        self.validate_result(request, result, observed_image_id=observed_image_id)
        return result

    def validate_result(
        self,
        request: RuntimeRequest,
        result: WorkerResult,
        *,
        observed_image_id: str | None = None,
    ) -> None:
        manifest, _ = self._resolve(request)
        if observed_image_id != manifest.approved_image_id:
            raise RuntimeContractError(
                "observed runtime image ID differs from approved pin"
            )
        if not (
            type(result) is WorkerResult
            and result.request == request
            and result.declared_runtime_version == manifest.declared_runtime_version
            and result.observed_image_id == observed_image_id
            and type(result.exit_code) is int
            and result.exit_code == 0
        ):
            raise RuntimeContractError("invalid runtime result or provenance")
        # This interface has no trusted evidence source for model/effort.
        if (
            result.telemetry != "UNVERIFIED"
            or result.observed_model is not None
            or result.observed_effort is not None
        ):
            raise RuntimeContractError("unverified model or effort telemetry")
