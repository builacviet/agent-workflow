"""Layer: Infrastructure
Responsibility: Persist dynamic agent and role routing configuration in the caller's Session.
Dependencies: Dynamic config domain objects, reader decoders, ORM models, and SQLAlchemy Session.
"""

from __future__ import annotations

import json

from sqlalchemy.orm import Session

from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RoleRoutingConfig,
    RoutingMatrixConfig,
)
from agent_workflow.infrastructure.database.models import (
    AgentConfigRow,
    RoleRoutingRow,
)
from agent_workflow.infrastructure.database.readers.dynamic_config_reader import (
    PostgresDynamicConfigReader,
    decode_agent_row,
    decode_role_routing_row,
)


def _encode_allowed_models(allowed_models: tuple[str, ...]) -> str:
    return json.dumps(list(allowed_models), separators=(",", ":"), allow_nan=False)


class PostgresDynamicConfigRepository:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._reader = PostgresDynamicConfigReader(session)

    def get_agent(self, agent_id: str) -> AgentConfig | None:
        return self._reader.get_agent(agent_id)

    def list_agents(self) -> tuple[AgentConfig, ...]:
        return self._reader.list_agents()

    def list_role_routing(self) -> tuple[RoleRoutingConfig, ...]:
        return self._reader.list_role_routing()

    def list_routing_matrix(self) -> tuple[RoutingMatrixConfig, ...]:
        return self._reader.list_routing_matrix()

    def upsert_agent(self, config: AgentConfig, now: float) -> AgentConfig:
        encoded_models = _encode_allowed_models(config.allowed_models)
        row = self._session.get(AgentConfigRow, config.agent_id)
        if row is None:
            row = AgentConfigRow(
                agent_id=config.agent_id,
                runtime=config.runtime,
                provider=config.provider,
                default_model=config.default_model,
                default_effort=config.default_effort,
                allowed_models=encoded_models,
                enabled=config.enabled,
                updated_at=now,
            )
            self._session.add(row)
        else:
            row.runtime = config.runtime
            row.provider = config.provider
            row.default_model = config.default_model
            row.default_effort = config.default_effort
            row.allowed_models = encoded_models
            row.enabled = config.enabled
            row.updated_at = now
        self._session.flush()
        return decode_agent_row(row)

    def upsert_role_routing(
        self, routing: RoleRoutingConfig, now: float
    ) -> RoleRoutingConfig:
        row = self._session.get(RoleRoutingRow, (routing.role, routing.phase))
        if row is None:
            row = RoleRoutingRow(
                role=routing.role,
                phase=routing.phase,
                default_agent=routing.default_agent,
                updated_at=now,
            )
            self._session.add(row)
        else:
            row.default_agent = routing.default_agent
            row.updated_at = now
        self._session.flush()
        return decode_role_routing_row(row)

    def delete_agent(self, agent_id: str) -> bool:
        row = self._session.get(AgentConfigRow, agent_id)
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        return True
