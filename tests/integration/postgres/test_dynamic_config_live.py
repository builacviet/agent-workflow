"""Live PostgreSQL 16 integration tests for dynamic agent/role config and MCP validation."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

sa = pytest.importorskip("sqlalchemy")

from agent_workflow.app_config import AppConfig  # noqa: E402
from agent_workflow.application.runtime.dynamic_config_dtos import (  # noqa: E402
    UpsertAgentConfigInput,
    UpsertRoleRoutingInput,
)
from agent_workflow.application.runtime.use_cases.dynamic_config import (  # noqa: E402
    GetDynamicConfigUseCase,
    UpsertAgentConfigUseCase,
    UpsertRoleRoutingUseCase,
)
from agent_workflow.application.task.backlog_dtos import (  # noqa: E402
    CreateTaskInput,
    UpdateTaskInput,
)
from agent_workflow.application.task.use_cases.create_task import (  # noqa: E402
    CreateTaskUseCase,
)
from agent_workflow.application.task.use_cases.update_task import (  # noqa: E402
    UpdateTaskUseCase,
)
from agent_workflow.domain.exceptions import BusinessRuleError  # noqa: E402
from agent_workflow.domain.workflow_identity import REPOSITORY  # noqa: E402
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
    with _live_factory() as factory, factory.get_scoped_session() as session:
        uow = SqlAlchemyUnitOfWork(session)
        dyn_repo = PostgresDynamicConfigRepository(session)
        dyn_reader = PostgresDynamicConfigReader(session)

        UpsertAgentConfigUseCase(uow, dyn_repo, clock=lambda: 1000.0).execute(
            UpsertAgentConfigInput(
                agent_id="agy-review",
                runtime="agy",
                provider="google",
                default_model="gemini-4-neon-medium",
                default_effort="medium",
                allowed_models=("gemini-4-neon-medium",),
                enabled=True,
            )
        )
        UpsertRoleRoutingUseCase(uow, dyn_repo, clock=lambda: 1001.0).execute(
            UpsertRoleRoutingInput(
                role="reviewer",
                phase="review",
                default_agent="agy-review",
            )
        )

        snapshot = GetDynamicConfigUseCase(dyn_reader).execute()
        assert any(a.agent_id == "agy-review" for a in snapshot.agents)
        assert any(
            r.role == "reviewer" and r.phase == "review" for r in snapshot.role_routing
        )

        backlog_repo = PostgresTaskBacklogRepository(session)
        create_uc = CreateTaskUseCase(
            uow, backlog_repo, clock=lambda: 1002.0, agent_config_reader=dyn_reader
        )
        update_uc = UpdateTaskUseCase(
            uow, backlog_repo, clock=lambda: 1003.0, agent_config_reader=dyn_reader
        )

        with pytest.raises(BusinessRuleError, match="not in allowed_models"):
            create_uc.execute(
                CreateTaskInput(
                    task_id="PG-LIVE-BAD",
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
                            "agent": "agy-review",
                            "model": "gemini-neon",
                        }
                    },
                )
            )

        created = create_uc.execute(
            CreateTaskInput(
                task_id="PG-LIVE-OK",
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
                        "agent": "agy-review",
                        "provider": "google",
                        "model": "gemini-4-neon-medium",
                        "effort": "medium",
                    }
                },
            )
        )
        assert created.task_id == "PG-LIVE-OK"

        with pytest.raises(BusinessRuleError, match="not in allowed_models"):
            update_uc.execute(
                UpdateTaskInput(
                    task_id="PG-LIVE-OK",
                    phase_assignments={
                        "reviewer.review": {
                            "agent": "agy-review",
                            "model": "gemini-neon",
                        }
                    },
                )
            )
