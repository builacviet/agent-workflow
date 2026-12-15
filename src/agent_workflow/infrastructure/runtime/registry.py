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
from agent_workflow.infrastructure.config.controller_settings import (
    AgentSettings,
    RoleSettings,
)
from agent_workflow.infrastructure.config.resolved_controller import WorkerSettings
from agent_workflow.infrastructure.runtime.codex_plugin import CodexCLIPlugin


def runtime_spec_from_config(config: WorkerSettings) -> RuntimeSpec:
    """Resolve the current operator selection without executing an adapter."""
    return RuntimeSpec(config.runtime, config.provider, config.model, config.effort)


def _spec_from_agent(
    agent: AgentSettings,
    *,
    provider_override: str | None = None,
    model_override: str | None = None,
    effort_override: str | None = None,
) -> RuntimeSpec:
    if agent.enabled is not True:
        raise RuntimeAdmissionError("disabled agent in phase_assignments")
    provider = provider_override if provider_override is not None else agent.provider
    if agent.allowed_providers is not None:
        if provider not in agent.allowed_providers:
            raise RuntimeAdmissionError("provider override not in allowed_providers")
    elif provider != agent.provider:
        raise RuntimeAdmissionError("provider override not permitted")
    model = model_override if model_override is not None else agent.resolved_model
    if agent.allowed_models is not None:
        if model not in agent.allowed_models:
            raise RuntimeAdmissionError("model override not in allowed_models")
    elif model != agent.resolved_model:
        raise RuntimeAdmissionError("model override not permitted")
    effort = effort_override if effort_override is not None else agent.resolved_effort
    return RuntimeSpec(agent.runtime, provider, model, effort, agent_id=agent.id)


def resolve_phase_runtime_spec(
    *,
    spec_json: str,
    agents: tuple[AgentSettings, ...],
    roles: tuple[RoleSettings, ...] = (),
    phase_key: str = "dev.code",
    fallback_config: WorkerSettings | None = None,
) -> RuntimeSpec:
    """Resolve <role>.<phase> runtime spec from task phase_assignments or YAML roles."""
    parts = phase_key.split(".") if isinstance(phase_key, str) else []
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise RuntimeAdmissionError("invalid phase_key")
    role_id, phase_name = parts
    try:
        metadata = json.loads(spec_json)
    except (TypeError, ValueError):
        raise RuntimeAdmissionError("invalid persisted task metadata") from None
    if not isinstance(metadata, Mapping):
        raise RuntimeAdmissionError("invalid persisted task metadata")

    catalog = {agent.id: agent for agent in agents}
    raw_assignments = metadata.get("phase_assignments")
    if raw_assignments is not None and not isinstance(raw_assignments, Mapping):
        raise RuntimeAdmissionError("invalid phase_assignments in task metadata")

    raw_phase = raw_assignments.get(phase_key) if raw_assignments is not None else None
    if raw_phase is not None:
        try:
            validated = validate_phase_assignments({phase_key: raw_phase})
        except BusinessRuleError:
            raise RuntimeAdmissionError(
                f"invalid {phase_key} phase assignment"
            ) from None
        phase_assignment = validated[phase_key]
        agent = catalog.get(phase_assignment.agent)
        if agent is None:
            raise RuntimeAdmissionError("unknown agent in phase_assignments")
        return _spec_from_agent(
            agent,
            provider_override=phase_assignment.provider,
            model_override=phase_assignment.model,
            effort_override=phase_assignment.effort,
        )

    role_map = {(role.id, role.phase): role for role in roles}
    role_entry = role_map.get((role_id, phase_name))
    if role_entry is not None:
        agent = catalog.get(role_entry.resolved_agent)
        if agent is None:
            raise RuntimeAdmissionError("unknown default agent for role phase")
        return _spec_from_agent(agent)

    if fallback_config is not None:
        return runtime_spec_from_config(fallback_config)

    raise RuntimeAdmissionError(f"no agent configured for {phase_key}")


def resolve_task_runtime_spec(
    config: WorkerSettings,
    agents: tuple[AgentSettings, ...],
    assignment: CoderAssignmentOutput,
) -> RuntimeSpec:
    """Resolve dev.code phase_assignments from persisted task metadata against YAML agents."""
    return resolve_phase_runtime_spec(
        spec_json=assignment.context.task.spec_json,
        agents=agents,
        phase_key="dev.code",
        fallback_config=config,
    )


def resolve_runtime_agent(
    config: WorkerSettings,
    spec: RuntimeSpec,
    agents: tuple[AgentSettings, ...],
) -> AgentSettings | None:
    """Admit the spec and return the exact catalog agent when it names one."""
    if spec == runtime_spec_from_config(config):
        return None
    for agent in agents:
        if spec.agent_id is not None and agent.id != spec.agent_id:
            continue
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
            return agent if spec.agent_id is not None else None
    raise RuntimeContractError("runtime request differs from claim or config")


def spec_allowed_by_agents(
    config: WorkerSettings,
    spec: RuntimeSpec,
    agents: tuple[AgentSettings, ...],
) -> bool:
    """Return whether the Worker settings or catalog admit this spec."""
    try:
        resolve_runtime_agent(config, spec, agents)
    except RuntimeContractError:
        return False
    return True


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
            if request.spec.effort is not None:
                approved.add(("WFC_PLUGIN_EFFORT", request.spec.effort))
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
