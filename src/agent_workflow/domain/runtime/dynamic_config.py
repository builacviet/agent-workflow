"""Layer: Domain
Responsibility: Define immutable dynamic agent/role config value objects and pure validation invariants.
Dependencies: Canonical domain exceptions and task backlog phase assignment types.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.task.backlog import PhaseAssignment, validate_storage_text

_NAME_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
_TEXT_RE = re.compile(r"^\S(?:.*\S)?$")
_MAX_NAME_LENGTH = 100
_MAX_TEXT_LENGTH = 200
_MAX_ALLOWED_MODELS = 64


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
