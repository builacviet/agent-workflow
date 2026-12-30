"""Layer: Application
Responsibility: Define immutable DTOs for reading and updating dynamic agent and role routing config.
Dependencies: Standard library dataclasses and Domain dynamic config value objects.
"""

from __future__ import annotations

from dataclasses import dataclass

from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RoleRoutingConfig,
    RoutingMatrixConfig,
)


@dataclass(frozen=True)
class DynamicConfigSnapshot:
    agents: tuple[AgentConfig, ...]
    role_routing: tuple[RoleRoutingConfig, ...]
    routing_matrix: tuple[RoutingMatrixConfig, ...] = ()


@dataclass(frozen=True)
class UpsertAgentConfigInput:
    agent_id: str
    runtime: str
    provider: str
    default_model: str
    allowed_models: tuple[str, ...]
    default_effort: str | None = None
    enabled: bool = True


@dataclass(frozen=True)
class UpsertRoleRoutingInput:
    role: str
    phase: str
    default_agent: str
