"""Layer: Domain
Responsibility: Define immutable dynamic agent/role config value objects and pure validation invariants.
Dependencies: Canonical domain exceptions and task backlog phase assignment types.
"""

from __future__ import annotations

import hashlib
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


def effective_agent_models(
    agent: AgentConfig, runtime_models: tuple[RuntimeModelConfig, ...] = ()
) -> tuple[str, ...]:
    """Intersect explicit restrictions with the catalog, or inherit its enabled models."""
    if not runtime_models:
        return agent.allowed_models
    return tuple(
        item.model
        for item in runtime_models
        if item.enabled
        and (item.runtime, item.provider) == (agent.runtime, agent.provider)
        and (not agent.allowed_models or item.model in agent.allowed_models)
    )


def _model_match(models: tuple[str, ...], model_prefix: str) -> str | None:
    if model_prefix in models:
        return model_prefix
    return next(
        (model for model in models if model.startswith(model_prefix + "-")),
        None,
    )


def snapshot_phase_assignments(
    *,
    risk_level: str,
    allowed_write_paths: tuple[str, ...],
    agents: tuple[AgentConfig, ...],
    role_routing: tuple[RoleRoutingConfig, ...],
    routing_matrix: tuple["RoutingMatrixConfig", ...] = (),
    runtime_models: tuple[RuntimeModelConfig, ...] = (),
    worker_profile: str = "backend-py",
    rotation_key: str | None = None,
) -> dict[str, PhaseAssignment]:
    """Choose enabled coder/reviewer agents and snapshot their effective runtime settings."""
    tier = routing_tier(risk_level, allowed_write_paths)
    matrix = tuple(
        sorted(
            (
                item
                for item in routing_matrix
                if item.task_tier == tier and item.worker_profile == worker_profile
            ),
            key=lambda item: item.priority,
        )
    )
    if not matrix:
        raise BusinessRuleError(
            f"no routing matrix candidates for profile={worker_profile!r}, tier={tier!r}"
        )
    enabled = tuple(agent for agent in agents if agent.enabled)
    routing = {(item.role, item.phase): item.default_agent for item in role_routing}

    def choose(
        role: str,
        phase: str,
        *,
        prefer_distinct_quota: str | None = None,
        exclude_provider: str | None = None,
    ):
        entries = tuple(
            item for item in matrix if (item.role, item.phase) == (role, phase)
        )
        preferred = routing.get((role, phase))
        candidates = []
        for item in entries:
            for agent in enabled:
                model = _model_match(
                    effective_agent_models(agent, runtime_models), item.preferred_model
                )
                if model is None or (
                    exclude_provider and agent.provider == exclude_provider
                ):
                    continue
                catalog_entry = next(
                    (
                        entry
                        for entry in runtime_models
                        if (entry.runtime, entry.provider, entry.model)
                        == (agent.runtime, agent.provider, model)
                    ),
                    None,
                )
                desired_effort = _resolve_compatible_effort(
                    model, item.preferred_effort
                )
                if catalog_entry is not None and (
                    catalog_entry.quota_bucket != item.quota_bucket
                    or (
                        desired_effort is not None
                        and desired_effort not in catalog_entry.supported_efforts
                    )
                ):
                    continue
                candidates.append(
                    (
                        0
                        if prefer_distinct_quota is None
                        or item.quota_bucket != prefer_distinct_quota
                        else 1,
                        item.priority,
                        0 if agent.agent_id == preferred else 1,
                        agent.agent_id,
                        item,
                        agent,
                        model,
                    )
                )
        if not candidates:
            if role == "reviewer" and tier == "strict" and exclude_provider:
                raise BusinessRuleError(
                    "strict tier requires a cross-provider reviewer"
                )
            if role == "dev" and phase == "code":
                raise BusinessRuleError("missing enabled default agent for dev.code")
            raise BusinessRuleError(
                f"no enabled routing candidate for {role}.{phase} profile={worker_profile!r} tier={tier!r}"
            )
        candidates.sort(key=lambda value: value[:4])
        if rotation_key:
            best_quota_rank = candidates[0][0]
            best_priority = candidates[0][1]
            tier_pool = [
                candidate
                for candidate in candidates
                if candidate[0] == best_quota_rank and candidate[1] == best_priority
            ]
            digest = hashlib.sha256(
                f"{rotation_key}:{role}:{phase}:{tier}".encode("utf-8")
            ).digest()
            selected = tier_pool[int.from_bytes(digest[:8], "big") % len(tier_pool)]
        else:
            selected = candidates[0]
        _, _, _, _, item, agent, model = selected
        return agent, model, item

    coder, coder_model, coder_route = choose("dev", "code")
    desired_coder_effort = coder_route.preferred_effort
    coder_assignment = PhaseAssignment(
        agent=coder.agent_id,
        provider=coder.provider,
        model=coder_model,
        effort=_resolve_compatible_effort(coder_model, desired_coder_effort),
    )
    reviewer, reviewer_model, reviewer_route = choose(
        "reviewer",
        "review",
        prefer_distinct_quota=coder_route.quota_bucket,
        exclude_provider=coder.provider if tier == "strict" else None,
    )
    if tier == "strict" and reviewer.provider == coder.provider:
        raise BusinessRuleError("strict tier requires a cross-provider reviewer")

    return {
        "dev.code": coder_assignment,
        "reviewer.review": PhaseAssignment(
            agent=reviewer.agent_id,
            provider=reviewer.provider,
            model=reviewer_model,
            effort=_resolve_compatible_effort(
                reviewer_model, reviewer_route.preferred_effort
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
class RuntimeModelConfig:
    runtime: str
    model: str
    provider: str
    quota_bucket: str
    supported_efforts: tuple[str, ...]
    enabled: bool = True
    updated_at: float = 0.0


def validate_runtime_model_config(
    *,
    runtime: object,
    model: object,
    provider: object,
    quota_bucket: object,
    supported_efforts: object,
    enabled: object = True,
    updated_at: float = 0.0,
) -> RuntimeModelConfig:
    """Validate catalog entries at application and persistence boundaries."""
    valid_runtime = _validate_slug(runtime, "runtime")
    valid_provider = _validate_slug(provider, "provider")
    valid_bucket = _validate_slug(quota_bucket, "quota_bucket")
    if (
        type(model) is not str
        or len(model) > _MAX_TEXT_LENGTH
        or not re.fullmatch(r"[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*", model)
    ):
        raise BusinessRuleError("model must be a valid model slug")
    if type(supported_efforts) not in (list, tuple) or len(supported_efforts) > len(
        _EFFORT_SUFFIXES
    ):
        raise BusinessRuleError("supported_efforts must be a list of effort values")
    if any(
        type(effort) is not str or effort not in _EFFORT_SUFFIXES
        for effort in supported_efforts
    ):
        raise BusinessRuleError("unsupported effort value")
    if len(set(supported_efforts)) != len(supported_efforts):
        raise BusinessRuleError("supported_efforts must be unique")
    if type(enabled) is not bool:
        raise BusinessRuleError("enabled must be a boolean")
    return RuntimeModelConfig(
        valid_runtime,
        model,
        valid_provider,
        valid_bucket,
        tuple(supported_efforts),
        enabled,
        updated_at,
    )


@dataclass(frozen=True)
class RoleRoutingConfig:
    role: str
    phase: str
    default_agent: str
    updated_at: float = 0.0


@dataclass(frozen=True)
class RoutingMatrixConfig:
    role: str
    phase: str
    worker_profile: str
    task_tier: str
    preferred_model: str
    preferred_effort: str | None
    priority: int
    quota_bucket: str
    updated_at: float = 0.0


def validate_routing_matrix_config(
    *,
    role: object,
    phase: object,
    worker_profile: object,
    task_tier: object,
    preferred_model: object,
    preferred_effort: object,
    priority: object,
    quota_bucket: object,
    updated_at: float = 0.0,
) -> RoutingMatrixConfig:
    valid_role = _validate_slug(role, "role")
    valid_phase = _validate_slug(phase, "phase")
    valid_profile = _validate_slug(worker_profile, "worker_profile")
    if task_tier not in ("fast", "standard", "strict"):
        raise BusinessRuleError("task_tier must be fast, standard, or strict")
    if type(priority) is not int or priority < 0:
        raise BusinessRuleError("priority must be a nonnegative integer")
    return RoutingMatrixConfig(
        role=valid_role,
        phase=valid_phase,
        worker_profile=valid_profile,
        task_tier=task_tier,
        preferred_model=_validate_required_text(preferred_model, "preferred_model"),
        preferred_effort=_validate_optional_text(preferred_effort, "preferred_effort"),
        priority=priority,
        quota_bucket=_validate_slug(quota_bucket, "quota_bucket"),
        updated_at=updated_at,
    )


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
    if len(allowed_models) > _MAX_ALLOWED_MODELS:
        raise BusinessRuleError("allowed_models has too many entries")
    normalized_models = tuple(
        dict.fromkeys(
            _validate_required_text(item, "allowed_models") for item in allowed_models
        )
    )
    if normalized_models and valid_model not in normalized_models:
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
    runtime_models: tuple[RuntimeModelConfig, ...] = (),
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
        if effective_model not in effective_agent_models(agent, runtime_models):
            raise BusinessRuleError(
                f"model {effective_model!r} is not in allowed_models for agent {assignment.agent} in phase_assignments.{phase_key}"
            )
        entry = next(
            (
                item
                for item in runtime_models
                if (item.runtime, item.provider, item.model)
                == (agent.runtime, agent.provider, effective_model)
            ),
            None,
        )
        effort = (
            assignment.effort if assignment.effort is not None else agent.default_effort
        )
        if (
            entry is not None
            and effort is not None
            and effort not in entry.supported_efforts
        ):
            raise BusinessRuleError(f"unsupported effort for model {effective_model!r}")
