"""Layer: Application
Responsibility: Declare persistence and read-only query ports for dynamic agent and role routing config.
Dependencies: Domain dynamic config value objects.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RoleRoutingConfig,
    RoutingMatrixConfig,
)


class IDynamicConfigReader(Protocol):
    def list_agents(self) -> tuple[AgentConfig, ...]: ...

    def get_agent(self, agent_id: str) -> AgentConfig | None: ...

    def get_agents_by_ids(self, agent_ids: Sequence[str]) -> dict[str, AgentConfig]: ...

    def list_role_routing(self) -> tuple[RoleRoutingConfig, ...]: ...

    def get_role_routing(self, role: str, phase: str) -> RoleRoutingConfig | None: ...

    def list_routing_matrix(self) -> tuple[RoutingMatrixConfig, ...]: ...


class IDynamicConfigRepository(Protocol):
    def get_agent(self, agent_id: str) -> AgentConfig | None: ...

    def list_agents(self) -> tuple[AgentConfig, ...]: ...

    def list_role_routing(self) -> tuple[RoleRoutingConfig, ...]: ...

    def list_routing_matrix(self) -> tuple[RoutingMatrixConfig, ...]: ...

    def upsert_agent(self, config: AgentConfig, now: float) -> AgentConfig: ...

    def upsert_role_routing(
        self, routing: RoleRoutingConfig, now: float
    ) -> RoleRoutingConfig: ...

    def delete_agent(self, agent_id: str) -> bool: ...
