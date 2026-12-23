"""Layer: Application
Responsibility: Read and update dynamic agent and role routing configuration in PostgreSQL.
Dependencies: Unit of Work port, dynamic config ports/DTOs, and Domain dynamic config rules.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.runtime.dynamic_config_dtos import (
    DynamicConfigSnapshot,
    UpsertAgentConfigInput,
    UpsertRoleRoutingInput,
)
from agent_workflow.application.runtime.dynamic_config_ports import (
    IDynamicConfigReader,
    IDynamicConfigRepository,
)
from agent_workflow.application.shared.unit_of_work import IUnitOfWork
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RoleRoutingConfig,
    validate_agent_config,
    validate_role_routing,
)


class GetDynamicConfigUseCase:
    def __init__(self, reader: IDynamicConfigReader) -> None:
        self._reader = reader

    def execute(self) -> DynamicConfigSnapshot:
        return DynamicConfigSnapshot(
            agents=self._reader.list_agents(),
            role_routing=self._reader.list_role_routing(),
        )


class UpsertAgentConfigUseCase:
    def __init__(
        self,
        uow: IUnitOfWork,
        repository: IDynamicConfigRepository,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._uow = uow
        self._repository = repository
        self._clock = clock

    def execute(self, request: UpsertAgentConfigInput) -> AgentConfig:
        if type(request) is not UpsertAgentConfigInput:
            raise InvalidApplicationRequestError("UpsertAgentConfigInput is required")
        now = self._clock()
        config = validate_agent_config(
            agent_id=request.agent_id,
            runtime=request.runtime,
            provider=request.provider,
            default_model=request.default_model,
            default_effort=request.default_effort,
            allowed_models=request.allowed_models,
            enabled=request.enabled,
            updated_at=now,
        )
        with self._uow:
            stored = self._repository.upsert_agent(config, now)
            self._uow.commit()
        return stored


class UpsertRoleRoutingUseCase:
    def __init__(
        self,
        uow: IUnitOfWork,
        repository: IDynamicConfigRepository,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._uow = uow
        self._repository = repository
        self._clock = clock

    def execute(self, request: UpsertRoleRoutingInput) -> RoleRoutingConfig:
        if type(request) is not UpsertRoleRoutingInput:
            raise InvalidApplicationRequestError("UpsertRoleRoutingInput is required")
        now = self._clock()
        routing = validate_role_routing(
            role=request.role,
            phase=request.phase,
            default_agent=request.default_agent,
            updated_at=now,
        )
        with self._uow:
            if self._repository.get_agent(routing.default_agent) is None:
                raise BusinessRuleError(
                    f"unknown default_agent for role routing: {routing.default_agent}"
                )
            stored = self._repository.upsert_role_routing(routing, now)
            self._uow.commit()
        return stored
