"""Live PostgreSQL 16 integration tests for dynamic agent/role config and MCP validation."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace

import pytest

sa = pytest.importorskip("sqlalchemy")
from sqlalchemy import delete  # noqa: E402

from agent_workflow.app_config import AppConfig  # noqa: E402
from agent_workflow.application.runtime.dynamic_config_dtos import (  # noqa: E402
    UpsertAgentConfigInput,
    UpsertRoleRoutingInput,
    UpsertRuntimeModelInput,
)
from agent_workflow.application.runtime.use_cases.dynamic_config import (  # noqa: E402
    DeleteRuntimeModelUseCase,
    GetDynamicConfigUseCase,
    UpsertAgentConfigUseCase,
    UpsertRoleRoutingUseCase,
    UpsertRuntimeModelUseCase,
)
from agent_workflow.application.task.backlog_dtos import (  # noqa: E402
    CreateTaskInput,
    UpdateTaskInput,
)
from agent_workflow.application.task.use_cases.create_task import (  # noqa: E402
    CreateTaskUseCase,
    validate_task_phase_assignments_against_db,
)
from agent_workflow.application.task.use_cases.update_task import (  # noqa: E402
    UpdateTaskUseCase,
)
from agent_workflow.domain.exceptions import BusinessRuleError  # noqa: E402
from agent_workflow.domain.task.backlog import PhaseAssignment  # noqa: E402
from agent_workflow.domain.workflow_identity import REPOSITORY  # noqa: E402
from agent_workflow.infrastructure.database.models import (  # noqa: E402
    AgentConfigRow,
    RoleRoutingRow,
    RuntimeModelRow,
    Task,
    TaskEvent,
)
from agent_workflow.infrastructure.database.readers.dynamic_config_reader import (  # noqa: E402
    PostgresDynamicConfigReader,
)
from agent_workflow.infrastructure.database.repositories.dynamic_config_repository import (  # noqa: E402
    PostgresDynamicConfigRepository,
)
from agent_workflow.infrastructure.database.repositories.task_backlog_repository import (  # noqa: E402
    PostgresTaskBacklogRepository,
)
from agent_workflow.infrastructure.database.session_factory import (  # noqa: E402
    PostgresFactory,
)
from agent_workflow.infrastructure.database.unit_of_work import (  # noqa: E402
    SqlAlchemyUnitOfWork,
)


@contextmanager
def _live_factory() -> Iterator[PostgresFactory]:
    dsn = os.environ.get("PG_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PG_TEST_DSN not supplied")
    factory = PostgresFactory.open(AppConfig(pg_runtime_dsn=dsn))
    try:
        yield factory
    finally:
        factory.close()


def test_pg16_dynamic_config_roundtrip_and_task_validation():
    suffix = uuid.uuid4().hex[:8]
    agent_id = f"agy-review-live-{suffix}"
    role = f"reviewer-live-{suffix}"
    bad_task_id = f"PG-LIVE-BAD-{suffix}"
    ok_task_id = f"PG-LIVE-OK-{suffix}"

    with _live_factory() as factory:
        try:
            with factory.get_scoped_session() as session:
                UpsertAgentConfigUseCase(
                    SqlAlchemyUnitOfWork(session),
                    PostgresDynamicConfigRepository(session),
                    clock=lambda: 1000.0,
                ).execute(
                    UpsertAgentConfigInput(
                        agent_id=agent_id,
                        runtime="agy",
                        provider="google",
                        default_model="gemini-4-neon",
                        default_effort="medium",
                        allowed_models=("gemini-4-neon",),
                        enabled=True,
                    )
                )

            with factory.get_scoped_session() as session:
                UpsertRoleRoutingUseCase(
                    SqlAlchemyUnitOfWork(session),
                    PostgresDynamicConfigRepository(session),
                    clock=lambda: 1001.0,
                ).execute(
                    UpsertRoleRoutingInput(
                        role=role,
                        phase="review",
                        default_agent=agent_id,
                    )
                )

            with factory.get_scoped_session() as session:
                snapshot = GetDynamicConfigUseCase(
                    PostgresDynamicConfigReader(session)
                ).execute()
            assert any(a.agent_id == agent_id for a in snapshot.agents)
            assert any(
                r.role == role and r.phase == "review" for r in snapshot.role_routing
            )

            with factory.get_scoped_session() as session:
                create_uc = CreateTaskUseCase(
                    SqlAlchemyUnitOfWork(session),
                    PostgresTaskBacklogRepository(session),
                    clock=lambda: 1002.0,
                    agent_config_reader=PostgresDynamicConfigReader(session),
                )
                with pytest.raises(BusinessRuleError, match="not in allowed_models"):
                    create_uc.execute(
                        CreateTaskInput(
                            task_id=bad_task_id,
                            title="Invalid model",
                            description="Desc",
                            acceptance_criteria=("AC-1",),
                            definition_of_done="DoD",
                            repository=REPOSITORY,
                            requested_effort="medium",
                            risk_level="low",
                            require_verified_effort=True,
                            context_paths=("README.md",),
                            phase_assignments={
                                "reviewer.review": {
                                    "agent": agent_id,
                                    "model": "gemini-neon",
                                }
                            },
                        )
                    )

            with factory.get_scoped_session() as session:
                create_uc = CreateTaskUseCase(
                    SqlAlchemyUnitOfWork(session),
                    PostgresTaskBacklogRepository(session),
                    clock=lambda: 1002.0,
                    agent_config_reader=PostgresDynamicConfigReader(session),
                )
                created = create_uc.execute(
                    CreateTaskInput(
                        task_id=ok_task_id,
                        title="Valid model",
                        description="Desc",
                        acceptance_criteria=("AC-1",),
                        definition_of_done="DoD",
                        repository=REPOSITORY,
                        requested_effort="medium",
                        risk_level="low",
                        require_verified_effort=True,
                        context_paths=("README.md",),
                        phase_assignments={
                            "reviewer.review": {
                                "agent": agent_id,
                                "provider": "google",
                                "model": "gemini-4-neon",
                                "effort": "medium",
                            }
                        },
                    )
                )
                assert created.task_id == ok_task_id

            with factory.get_scoped_session() as session:
                update_uc = UpdateTaskUseCase(
                    SqlAlchemyUnitOfWork(session),
                    PostgresTaskBacklogRepository(session),
                    clock=lambda: 1003.0,
                    agent_config_reader=PostgresDynamicConfigReader(session),
                )
                with pytest.raises(BusinessRuleError, match="not in allowed_models"):
                    update_uc.execute(
                        UpdateTaskInput(
                            task_id=ok_task_id,
                            phase_assignments={
                                "reviewer.review": {
                                    "agent": agent_id,
                                    "model": "gemini-neon",
                                }
                            },
                        )
                    )
        finally:
            with factory.transaction() as connection:
                connection.execute(
                    delete(TaskEvent).where(TaskEvent.task_id == ok_task_id)
                )
                connection.execute(delete(Task).where(Task.task_id == ok_task_id))
                connection.execute(
                    delete(RoleRoutingRow).where(
                        RoleRoutingRow.role == role,
                        RoleRoutingRow.phase == "review",
                    )
                )
                connection.execute(
                    delete(AgentConfigRow).where(AgentConfigRow.agent_id == agent_id)
                )


def test_pg16_runtime_model_crud_and_inherited_agent_admission():
    suffix = uuid.uuid4().hex[:8]
    agent_id = f"codex-catalog-live-{suffix}"
    request = UpsertRuntimeModelInput(
        "codex", f"gpt-live-{suffix}", "openai", "openai", ("medium", "high")
    )
    assignment = {
        "dev.code": PhaseAssignment(agent_id, "openai", request.model, "high")
    }
    with _live_factory() as factory:
        try:
            with factory.get_scoped_session() as session:
                created = UpsertRuntimeModelUseCase(
                    SqlAlchemyUnitOfWork(session),
                    PostgresDynamicConfigRepository(session),
                    clock=lambda: 2000.0,
                ).execute(request)
                assert created.updated_at == 2000.0
            with factory.get_scoped_session() as session:
                UpsertAgentConfigUseCase(
                    SqlAlchemyUnitOfWork(session),
                    PostgresDynamicConfigRepository(session),
                ).execute(
                    UpsertAgentConfigInput(
                        agent_id,
                        "codex",
                        "openai",
                        request.model,
                        default_effort="medium",
                    )
                )
            with factory.get_scoped_session() as session:
                reader = PostgresDynamicConfigReader(session)
                snapshot = GetDynamicConfigUseCase(reader).execute()
                assert created in snapshot.runtime_models
                assert reader.get_agent(agent_id).allowed_models == ()
                validate_task_phase_assignments_against_db(assignment, reader)
            with factory.get_scoped_session() as session:
                disabled = UpsertRuntimeModelUseCase(
                    SqlAlchemyUnitOfWork(session),
                    PostgresDynamicConfigRepository(session),
                ).execute(replace(request, enabled=False))
                assert disabled.enabled is False
            with factory.get_scoped_session() as session:
                with pytest.raises(BusinessRuleError, match="not in allowed_models"):
                    validate_task_phase_assignments_against_db(
                        assignment, PostgresDynamicConfigReader(session)
                    )
            with factory.get_scoped_session() as session:
                assert DeleteRuntimeModelUseCase(
                    SqlAlchemyUnitOfWork(session),
                    PostgresDynamicConfigRepository(session),
                ).execute(request.runtime, request.model)
            with factory.get_scoped_session() as session:
                assert not any(
                    item.model == request.model
                    for item in PostgresDynamicConfigReader(
                        session
                    ).list_runtime_models()
                )
        finally:
            with factory.transaction() as connection:
                connection.execute(
                    delete(AgentConfigRow).where(AgentConfigRow.agent_id == agent_id)
                )
                connection.execute(
                    delete(RuntimeModelRow).where(
                        RuntimeModelRow.runtime == request.runtime,
                        RuntimeModelRow.model == request.model,
                    )
                )
