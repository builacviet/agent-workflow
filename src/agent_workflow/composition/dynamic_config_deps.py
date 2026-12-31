"""Layer: Composition
Responsibility: Assemble scoped dynamic config use cases and resolve DB-overridden YAML catalogs.
Dependencies: Application dynamic config use cases, PostgreSQL adapters, and runtime registry.
"""

from __future__ import annotations

from time import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

from agent_workflow.app_config import AppConfig
from agent_workflow.application.runtime.use_cases.dynamic_config import (
    GetDynamicConfigUseCase,
    UpsertAgentConfigUseCase,
    UpsertRoleRoutingUseCase,
)
from agent_workflow.domain.runtime.dynamic_config import RuntimeModelConfig
from agent_workflow.infrastructure.config.controller_settings import (
    AgentSettings,
    RoleSettings,
)
from agent_workflow.infrastructure.database.readers.dynamic_config_reader import (
    PostgresDynamicConfigReader,
)
from agent_workflow.infrastructure.database.repositories.dynamic_config_repository import (
    PostgresDynamicConfigRepository,
)
from agent_workflow.infrastructure.database.session_factory import PostgresFactory
from agent_workflow.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from agent_workflow.infrastructure.runtime.registry import (
    apply_dynamic_config_overrides,
)


def create_get_dynamic_config_use_case(session: Session) -> GetDynamicConfigUseCase:
    return GetDynamicConfigUseCase(PostgresDynamicConfigReader(session))


def create_upsert_agent_config_use_case(
    session: Session,
) -> UpsertAgentConfigUseCase:
    return UpsertAgentConfigUseCase(
        SqlAlchemyUnitOfWork(session),
        PostgresDynamicConfigRepository(session),
        clock=time,
    )


def create_upsert_role_routing_use_case(
    session: Session,
) -> UpsertRoleRoutingUseCase:
    return UpsertRoleRoutingUseCase(
        SqlAlchemyUnitOfWork(session),
        PostgresDynamicConfigRepository(session),
        clock=time,
    )


def load_effective_agents_and_roles(
    factory: PostgresFactory,
    app_config: AppConfig,
) -> tuple[tuple[AgentSettings, ...], tuple[RoleSettings, ...]]:
    """Read dynamic config from PostgreSQL and overlay it onto YAML agents and roles."""
    with factory.get_scoped_session() as session:
        snapshot = create_get_dynamic_config_use_case(session).execute()
    return apply_dynamic_config_overrides(
        app_config.agents,
        app_config.roles,
        snapshot.agents,
        snapshot.role_routing,
        snapshot.runtime_models,
    )


def load_runtime_models(factory: PostgresFactory) -> tuple[RuntimeModelConfig, ...]:
    """Read the current model catalog in a short-lived adapter-owned scope."""
    with factory.get_scoped_session() as session:
        return PostgresDynamicConfigReader(session).list_runtime_models()
