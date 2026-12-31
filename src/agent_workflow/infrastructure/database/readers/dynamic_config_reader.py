"""Layer: Infrastructure
Responsibility: Read and validate persisted dynamic agent and role routing configuration.
Dependencies: Application dynamic config domain models, ORM models, and SQLAlchemy Session.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from agent_workflow.application.exceptions import CorruptedPersistenceDataError
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RoleRoutingConfig,
    RoutingMatrixConfig,
    RuntimeModelConfig,
    validate_agent_config,
    validate_role_routing,
    validate_routing_matrix_config,
    validate_runtime_model_config,
)
from agent_workflow.infrastructure.database.models import (
    AgentConfigRow,
    RoleRoutingRow,
    RoutingMatrixRow,
    RuntimeModelRow,
)


def decode_agent_row(row: AgentConfigRow) -> AgentConfig:
    """Decode and validate a persisted AgentConfigRow, failing closed on corruption."""
    try:
        raw_allowed = json.loads(row.allowed_models)
        if not isinstance(raw_allowed, list):
            raise TypeError
        return validate_agent_config(
            agent_id=row.agent_id,
            runtime=row.runtime,
            provider=row.provider,
            default_model=row.default_model,
            default_effort=row.default_effort,
            allowed_models=raw_allowed,
            enabled=bool(row.enabled),
            updated_at=float(row.updated_at),
        )
    except (TypeError, ValueError, RecursionError, BusinessRuleError):
        raise CorruptedPersistenceDataError(
            f"invalid persisted agent config: {row.agent_id!r}"
        ) from None


def decode_role_routing_row(row: RoleRoutingRow) -> RoleRoutingConfig:
    """Decode and validate a persisted RoleRoutingRow, failing closed on corruption."""
    try:
        return validate_role_routing(
            role=row.role,
            phase=row.phase,
            default_agent=row.default_agent,
            updated_at=float(row.updated_at),
        )
    except (TypeError, ValueError, BusinessRuleError):
        raise CorruptedPersistenceDataError(
            f"invalid persisted role routing: {row.role!r}.{row.phase!r}"
        ) from None


def decode_runtime_model_row(row: RuntimeModelRow) -> RuntimeModelConfig:
    try:
        return validate_runtime_model_config(
            runtime=row.runtime,
            model=row.model,
            provider=row.provider,
            quota_bucket=row.quota_bucket,
            supported_efforts=json.loads(row.supported_efforts),
            enabled=row.enabled,
            updated_at=float(row.updated_at),
        )
    except (TypeError, ValueError, RecursionError, BusinessRuleError):
        raise CorruptedPersistenceDataError("invalid persisted runtime model") from None


class PostgresDynamicConfigReader:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list_agents(self) -> tuple[AgentConfig, ...]:
        rows = (
            self._session.execute(
                select(AgentConfigRow).order_by(AgentConfigRow.agent_id.asc())
            )
            .scalars()
            .all()
        )
        return tuple(decode_agent_row(row) for row in rows)

    def get_agent(self, agent_id: str) -> AgentConfig | None:
        row = self._session.get(AgentConfigRow, agent_id)
        return decode_agent_row(row) if row is not None else None

    def get_agents_by_ids(self, agent_ids: Sequence[str]) -> dict[str, AgentConfig]:
        unique_ids = tuple(dict.fromkeys(agent_ids))
        if not unique_ids:
            return {}
        rows = (
            self._session.execute(
                select(AgentConfigRow).where(AgentConfigRow.agent_id.in_(unique_ids))
            )
            .scalars()
            .all()
        )
        return {row.agent_id: decode_agent_row(row) for row in rows}

    def list_role_routing(self) -> tuple[RoleRoutingConfig, ...]:
        rows = (
            self._session.execute(
                select(RoleRoutingRow).order_by(
                    RoleRoutingRow.role.asc(), RoleRoutingRow.phase.asc()
                )
            )
            .scalars()
            .all()
        )
        return tuple(decode_role_routing_row(row) for row in rows)

    def get_role_routing(self, role: str, phase: str) -> RoleRoutingConfig | None:
        row = self._session.get(RoleRoutingRow, (role, phase))
        return decode_role_routing_row(row) if row is not None else None

    def list_routing_matrix(self) -> tuple[RoutingMatrixConfig, ...]:
        rows = (
            self._session.execute(
                select(RoutingMatrixRow).order_by(
                    RoutingMatrixRow.priority,
                    RoutingMatrixRow.role,
                    RoutingMatrixRow.phase,
                )
            )
            .scalars()
            .all()
        )
        try:
            return tuple(
                validate_routing_matrix_config(
                    role=row.role,
                    phase=row.phase,
                    worker_profile=row.worker_profile,
                    task_tier=row.task_tier,
                    preferred_model=row.preferred_model,
                    preferred_effort=row.preferred_effort,
                    priority=row.priority,
                    quota_bucket=row.quota_bucket,
                    updated_at=float(row.updated_at),
                )
                for row in rows
            )
        except (TypeError, ValueError, BusinessRuleError):
            raise CorruptedPersistenceDataError(
                "invalid persisted routing matrix"
            ) from None

    def list_runtime_models(self) -> tuple[RuntimeModelConfig, ...]:
        rows = (
            self._session.execute(
                select(RuntimeModelRow).order_by(
                    RuntimeModelRow.runtime, RuntimeModelRow.model
                )
            )
            .scalars()
            .all()
        )
        return tuple(decode_runtime_model_row(row) for row in rows)
