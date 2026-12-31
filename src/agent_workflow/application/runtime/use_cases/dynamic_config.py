"""Layer: Application
Responsibility: Read and update dynamic agent and routing configuration in PostgreSQL.
Dependencies: Unit of Work port, dynamic config ports/DTOs, and Domain dynamic config rules.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.runtime.dynamic_config_dtos import (
    DynamicConfigSnapshot,
    UpsertAgentConfigInput,
    UpsertRuntimeModelInput,
)
from agent_workflow.application.runtime.dynamic_config_ports import (
    IDynamicConfigReader,
    IDynamicConfigRepository,
)
from agent_workflow.application.shared.unit_of_work import IUnitOfWork
from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RuntimeModelConfig,
    validate_agent_config,
    validate_runtime_model_config,
)


class GetDynamicConfigUseCase:
    def __init__(self, reader: IDynamicConfigReader) -> None:
        self._reader = reader

    def execute(self) -> DynamicConfigSnapshot:
        return DynamicConfigSnapshot(
            agents=self._reader.list_agents(),
            routing_matrix=self._reader.list_routing_matrix(),
            runtime_models=self._reader.list_runtime_models(),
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


class DeleteAgentConfigUseCase:
    def __init__(
        self,
        uow: IUnitOfWork,
        repository: IDynamicConfigRepository,
    ) -> None:
        self._uow = uow
        self._repository = repository

    def execute(self, agent_id: str) -> bool:
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise InvalidApplicationRequestError("agent_id is required")
        cleaned_id = agent_id.strip()
        with self._uow:
            deleted = self._repository.delete_agent(cleaned_id)
            if deleted:
                self._uow.commit()
        return deleted


class UpsertRuntimeModelUseCase:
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

    def execute(self, request: UpsertRuntimeModelInput) -> RuntimeModelConfig:
        if type(request) is not UpsertRuntimeModelInput:
            raise InvalidApplicationRequestError("UpsertRuntimeModelInput is required")
        now = self._clock()
        config = validate_runtime_model_config(
            runtime=request.runtime,
            model=request.model,
            provider=request.provider,
            quota_bucket=request.quota_bucket,
            supported_efforts=request.supported_efforts,
            enabled=request.enabled,
            updated_at=now,
        )
        with self._uow:
            stored = self._repository.upsert_runtime_model(config, now)
            self._uow.commit()
        return stored


class DeleteRuntimeModelUseCase:
    def __init__(self, uow: IUnitOfWork, repository: IDynamicConfigRepository) -> None:
        self._uow = uow
        self._repository = repository

    def execute(self, runtime: str, model: str) -> bool:
        validated = validate_runtime_model_config(
            runtime=runtime,
            model=model,
            provider="default",
            quota_bucket="default",
            supported_efforts=(),
        )
        with self._uow:
            deleted = self._repository.delete_runtime_model(
                validated.runtime, validated.model
            )
            if deleted:
                self._uow.commit()
        return deleted
