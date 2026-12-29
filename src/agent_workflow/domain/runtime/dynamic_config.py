"""Layer: Domain
Responsibility: Define immutable dynamic agent/role config value objects and pure validation invariants.
Dependencies: Canonical domain exceptions and task backlog phase assignment types.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.protected_paths import find_protected_paths
from agent_workflow.domain.task.backlog import PhaseAssignment, validate_storage_text

_NAME_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
_TEXT_RE = re.compile(r"^\S(?:.*\S)?$")
_MAX_NAME_LENGTH = 100
_MAX_TEXT_LENGTH = 200
_MAX_ALLOWED_MODELS = 64

_FAST_MODELS = ("gemini-4-hydrogen", "gemini-4-helium")
_STANDARD_MODELS = ("gpt-6-luna", "gemini-4-hydrogen")
_STRICT_MODELS = ("gemini-4-neon", "claude-opus-5.5", "gpt-6-luna")
_EFFORT_SUFFIXES: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")


def _model_effort_suffix(model: str) -> str | None:
    for level in _EFFORT_SUFFIXES:
        if model.endswith(f"-{level}"):
            return level
    return None


def _resolve_compatible_effort(model: str, desired_effort: str | None) -> str | None:
    suffix = _model_effort_suffix(model)
    if suffix is not None and desired_effort is not None and desired_effort != suffix:
        return suffix
    return desired_effort


def routing_tier(risk_level: str, allowed_write_paths: tuple[str, ...]) -> str:
    """Return the deterministic routing tier for an authorized task."""
    if risk_level == "high" or find_protected_paths(allowed_write_paths):
        return "strict"
    if risk_level == "medium":
        return "standard"
    if risk_level == "low":
        return "fast"
    raise BusinessRuleError("risk_level must be low, medium, or high")


def _model_match(agent: AgentConfig, model_prefix: str) -> str | None:
    if model_prefix in agent.allowed_models:
        return model_prefix
    return next(
        (
            model
            for model in agent.allowed_models
            if model.startswith(model_prefix + "-")
        ),
        None,
    )


def snapshot_phase_assignments(
    *,
    risk_level: str,
    allowed_write_paths: tuple[str, ...],
    agents: tuple[AgentConfig, ...],
    role_routing: tuple[RoleRoutingConfig, ...],
) -> dict[str, PhaseAssignment]:
    """Choose enabled coder/reviewer agents and snapshot their effective runtime settings."""
    tier = routing_tier(risk_level, allowed_write_paths)
    model_preferences = {
        "fast": _FAST_MODELS,
        "standard": _STANDARD_MODELS,
        "strict": _STRICT_MODELS,
    }[tier]
    enabled = tuple(agent for agent in agents if agent.enabled)
    coder: AgentConfig | None = None
    selected_model: str | None = None
    for model_prefix in model_preferences:
        coder = next(
            (agent for agent in enabled if _model_match(agent, model_prefix)), None
        )
        if coder is not None:
            selected_model = _model_match(coder, model_prefix)
            break

    routing = {(item.role, item.phase): item.default_agent for item in role_routing}
    configured_coder = next(
        (agent for agent in enabled if agent.agent_id == routing.get(("dev", "code"))),
        None,
    )
    if configured_coder is not None:
        configured_model = next(
            (
                model
                for model_prefix in model_preferences
                if (model := _model_match(configured_coder, model_prefix)) is not None
            ),
            None,
        )
        if configured_model is not None:
            coder = configured_coder
            selected_model = configured_model
    if coder is None:
        for model_prefix in model_preferences:
            coder = next(
                (agent for agent in enabled if _model_match(agent, model_prefix)), None
            )
            if coder is not None:
                selected_model = _model_match(coder, model_prefix)
                break
        if coder is None:
            default_id = routing.get(("dev", "code"))
            coder = next(
                (agent for agent in enabled if agent.agent_id == default_id), None
            )
            if coder is None:
                raise BusinessRuleError("missing enabled default agent for dev.code")
            selected_model = coder.default_model

    coder_model = selected_model or coder.default_model
    desired_coder_effort = (
        "high"
        if tier in ("standard", "strict") and coder.provider == "openai"
        else ("medium" if tier == "standard" else coder.default_effort)
    )
    coder_assignment = PhaseAssignment(
        agent=coder.agent_id,
        provider=coder.provider,
        model=coder_model,
        effort=_resolve_compatible_effort(coder_model, desired_coder_effort),
    )
    reviewer_default = routing.get(("reviewer", "review"))
    reviewer_candidates = tuple(
        agent for agent in enabled if agent.provider != coder.provider
    )
    reviewer = next(
        (agent for agent in reviewer_candidates if agent.agent_id == reviewer_default),
        None,
    )
    if reviewer is None and tier in ("standard", "strict"):
        reviewer = next(iter(reviewer_candidates), None)
    if reviewer is None:
        reviewer = next(
            (agent for agent in enabled if agent.agent_id == reviewer_default), None
        )
    if reviewer is None and tier == "strict" and not reviewer_candidates:
        raise BusinessRuleError("strict tier requires a cross-provider reviewer")
    if reviewer is None:
        raise BusinessRuleError("missing enabled default agent for reviewer.review")
    if tier == "strict" and reviewer.provider == coder.provider:
        raise BusinessRuleError("strict tier requires a cross-provider reviewer")

    return {
        "dev.code": coder_assignment,
        "reviewer.review": PhaseAssignment(
            agent=reviewer.agent_id,
            provider=reviewer.provider,
            model=reviewer.default_model,
            effort=_resolve_compatible_effort(
                reviewer.default_model, reviewer.default_effort
            ),
        ),
    }


@dataclass(frozen=True)
class AgentConfig:
    agent_id: str
    runtime: str
    provider: str
    default_model: str
    default_effort: str | None
    allowed_models: tuple[str, ...]
    enabled: bool
    updated_at: float = 0.0


@dataclass(frozen=True)
class RoleRoutingConfig:
    role: str
    phase: str
    default_agent: str
    updated_at: float = 0.0


def _validate_slug(value: object, field_name: str) -> str:
    if (
        type(value) is not str
        or len(value) > _MAX_NAME_LENGTH
        or not _NAME_RE.fullmatch(value)
    ):
        raise BusinessRuleError(f"{field_name} must be a valid slug name")
    return value


def _validate_required_text(value: object, field_name: str) -> str:
    if (
        type(value) is not str
        or not 1 <= len(value) <= _MAX_TEXT_LENGTH
        or not _TEXT_RE.fullmatch(value)
    ):
        raise BusinessRuleError(f"{field_name} must be nonblank text")
    validate_storage_text(value, field_name)
    return value


def _validate_optional_text(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    return _validate_required_text(value, field_name)


def validate_agent_config(
    *,
    agent_id: object,
    runtime: object,
    provider: object,
    default_model: object,
    default_effort: object,
    allowed_models: object,
    enabled: object,
    updated_at: float = 0.0,
) -> AgentConfig:
    """Validate and normalize a dynamic agent configuration entry."""
    valid_agent_id = _validate_slug(agent_id, "agent_id")
    valid_runtime = _validate_slug(runtime, "runtime")
    valid_provider = _validate_slug(provider, "provider")
    valid_model = _validate_required_text(default_model, "default_model")
    valid_effort = _validate_optional_text(default_effort, "default_effort")
    if type(enabled) is not bool:
        raise BusinessRuleError("enabled must be a boolean")
    if type(allowed_models) not in (list, tuple):
        raise BusinessRuleError("allowed_models must be a list of strings")
    if not allowed_models:
        raise BusinessRuleError("allowed_models must not be empty")
    if len(allowed_models) > _MAX_ALLOWED_MODELS:
        raise BusinessRuleError("allowed_models has too many entries")
    normalized_models = tuple(
        dict.fromkeys(
            _validate_required_text(item, "allowed_models") for item in allowed_models
        )
    )
    if valid_model not in normalized_models:
        raise BusinessRuleError("default_model must be in allowed_models")
    return AgentConfig(
        agent_id=valid_agent_id,
        runtime=valid_runtime,
        provider=valid_provider,
        default_model=valid_model,
        default_effort=valid_effort,
        allowed_models=normalized_models,
        enabled=enabled,
        updated_at=updated_at,
    )


def validate_role_routing(
    *,
    role: object,
    phase: object,
    default_agent: object,
    updated_at: float = 0.0,
) -> RoleRoutingConfig:
    """Validate and normalize a dynamic role.phase routing entry."""
    return RoleRoutingConfig(
        role=_validate_slug(role, "role"),
        phase=_validate_slug(phase, "phase"),
        default_agent=_validate_slug(default_agent, "default_agent"),
        updated_at=updated_at,
    )


def validate_phase_assignments_against_agents(
    phase_assignments: Mapping[str, PhaseAssignment],
    agents: Mapping[str, AgentConfig],
) -> None:
    """Fail-closed check that every phase_assignment targets an enabled DB agent and allowed model."""
    for phase_key, assignment in phase_assignments.items():
        agent = agents.get(assignment.agent)
        if agent is None:
            raise BusinessRuleError(
                f"unknown agent in phase_assignments.{phase_key}: {assignment.agent}"
            )
        if agent.enabled is not True:
            raise BusinessRuleError(
                f"disabled agent in phase_assignments.{phase_key}: {assignment.agent}"
            )
        if assignment.provider is not None and assignment.provider != agent.provider:
            raise BusinessRuleError(
                f"provider mismatch for agent {assignment.agent} in phase_assignments.{phase_key}"
            )
        effective_model = (
            assignment.model if assignment.model is not None else agent.default_model
        )
        if effective_model not in agent.allowed_models:
            raise BusinessRuleError(
                f"model {effective_model!r} is not in allowed_models for agent {assignment.agent} in phase_assignments.{phase_key}"
            )
