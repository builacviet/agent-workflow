"""Unit tests for SH-05-1B dynamic agent/role config, DB validation, and Controller overrides."""

from __future__ import annotations

import importlib.util
import json
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from agent_workflow.application.exceptions import (
    CorruptedPersistenceDataError,
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
)
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.dynamic_config_dtos import (
    UpsertAgentConfigInput,
    UpsertRuntimeModelInput,
)
from agent_workflow.application.runtime.use_cases.dynamic_config import (
    DeleteRuntimeModelUseCase,
    GetDynamicConfigUseCase,
    UpsertAgentConfigUseCase,
    UpsertRuntimeModelUseCase,
)
from agent_workflow.application.task.backlog_dtos import (
    CreateTaskInput,
    UpdateTaskInput,
)
from agent_workflow.application.task.use_cases.create_task import CreateTaskUseCase
from agent_workflow.application.task.use_cases.update_task import UpdateTaskUseCase
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RoutingMatrixConfig,
    RuntimeModelConfig,
    effective_agent_models,
    snapshot_phase_assignments,
    validate_agent_config,
    validate_phase_assignments_against_agents,
    validate_runtime_model_config,
)
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.backlog import PhaseAssignment
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.infrastructure.config.controller_settings import (
    AgentSettings,
    RoleSettings,
)
from agent_workflow.infrastructure.config.resolved_controller import WorkerSettings
from agent_workflow.infrastructure.database.models import (
    AgentConfigRow,
    Base,
    RoutingMatrixRow,
    RuntimeModelRow,
    Task,
    TaskDependency,
)
from agent_workflow.infrastructure.database.readers.dynamic_config_reader import (
    PostgresDynamicConfigReader,
)
from agent_workflow.infrastructure.database.repositories.dynamic_config_repository import (
    PostgresDynamicConfigRepository,
)
from agent_workflow.infrastructure.database.repositories.task_backlog_repository import (
    PostgresTaskBacklogRepository,
)
from agent_workflow.infrastructure.runtime.registry import (
    apply_dynamic_config_overrides,
    resolve_phase_runtime_spec,
    resolve_task_runtime_spec,
)

IMAGE_A = "sha256:" + "1" * 64
IMAGE_B = "sha256:" + "2" * 64


@contextmanager
def _sqlite_session():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(
        engine,
        tables=[
            Task.__table__,
            TaskDependency.__table__,
            AgentConfigRow.__table__,
            RoutingMatrixRow.__table__,
            RuntimeModelRow.__table__,
        ],
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE task_events ("
                "event_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "task_id TEXT NOT NULL REFERENCES tasks(task_id), "
                "previous_status TEXT, "
                "next_status TEXT NOT NULL, "
                "action TEXT NOT NULL, "
                "sha TEXT, "
                "timestamp REAL NOT NULL, "
                "metadata TEXT NOT NULL"
                ")"
            )
        )
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


class _SqliteUoW:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._committed = False

    def __enter__(self) -> _SqliteUoW:
        self._committed = False
        return self

    def __exit__(self, exc_type, _exc, _tb) -> None:
        if exc_type is not None or not self._committed:
            self._session.rollback()

    def commit(self) -> None:
        self._session.commit()
        self._committed = True

    def rollback(self) -> None:
        self._session.rollback()


class _NoLockBacklogRepository(PostgresTaskBacklogRepository):
    def acquire_backlog_lock(self) -> None:
        return None


def _yaml_agent(
    agent_id: str = "agy-dev",
    *,
    runtime: str = "agy",
    provider: str = "google",
    model: str = "gemini-4-hydrogen-medium",
    effort: str | None = "medium",
    allowed_models: tuple[str, ...] = (
        "gemini-4-hydrogen-medium",
        "gemini-4-neon-medium",
    ),
    allowed_providers: tuple[str, ...] | None = ("google",),
) -> AgentSettings:
    return AgentSettings(
        id=agent_id,
        runtime=runtime,
        provider=provider,
        default_model=model,
        default_effort=effort,
        allowed_models=allowed_models,
        allowed_providers=allowed_providers,
        image=IMAGE_B,
        credential="agy-auth",
    )


def _yaml_role(
    role_id: str = "dev",
    phase: str = "code",
    default_agent: str = "agy-dev",
) -> RoleSettings:
    return RoleSettings(
        id=role_id,
        phase=phase,
        default_agent=default_agent,
        role_instructions=f"docs/roles/{role_id}.md",
        phase_instructions=f"docs/phases/{phase}.md",
    )


def _worker_settings() -> WorkerSettings:
    return WorkerSettings(
        repository=REPOSITORY,
        runtime="codex",
        provider="openai",
        model="gpt-5.4",
        effort="medium",
        trusted_git_image_id=IMAGE_A,
        agent_runtime_image_id=IMAGE_B,
    )


def test_domain_validate_agent_config_rejects_invalid():
    cfg = validate_agent_config(
        agent_id="agy-review",
        runtime="agy",
        provider="google",
        default_model="gemini-4-neon-medium",
        default_effort="medium",
        allowed_models=("gemini-4-neon-medium", "gemini-4-neon-high"),
        enabled=True,
    )
    assert cfg.agent_id == "agy-review"
    assert cfg.allowed_models == ("gemini-4-neon-medium", "gemini-4-neon-high")

    inherited = validate_agent_config(
        agent_id="agy-review",
        runtime="agy",
        provider="google",
        default_model="gemini-4-neon-medium",
        default_effort=None,
        allowed_models=(),
        enabled=True,
    )
    assert inherited.allowed_models == ()

    with pytest.raises(
        BusinessRuleError, match="default_model must be in allowed_models"
    ):
        validate_agent_config(
            agent_id="agy-review",
            runtime="agy",
            provider="google",
            default_model="gemini-neon",
            default_effort=None,
            allowed_models=("gemini-4-neon-medium",),
            enabled=True,
        )


def test_validate_phase_assignments_against_agents_fail_closed():
    agents = {
        "agy-review": AgentConfig(
            agent_id="agy-review",
            runtime="agy",
            provider="google",
            default_model="gemini-4-neon-medium",
            default_effort="medium",
            allowed_models=("gemini-4-neon-medium",),
            enabled=True,
        ),
        "disabled-agent": AgentConfig(
            agent_id="disabled-agent",
            runtime="agy",
            provider="google",
            default_model="gemini-4-neon-medium",
            default_effort=None,
            allowed_models=("gemini-4-neon-medium",),
            enabled=False,
        ),
    }
    validate_phase_assignments_against_agents(
        {
            "reviewer.review": PhaseAssignment(
                agent="agy-review",
                provider="google",
                model="gemini-4-neon-medium",
                effort="medium",
            )
        },
        agents,
    )

    with pytest.raises(BusinessRuleError, match="unknown agent"):
        validate_phase_assignments_against_agents(
            {"reviewer.review": PhaseAssignment(agent="missing-agent")},
            agents,
        )

    with pytest.raises(BusinessRuleError, match="disabled agent"):
        validate_phase_assignments_against_agents(
            {"reviewer.review": PhaseAssignment(agent="disabled-agent")},
            agents,
        )

    with pytest.raises(BusinessRuleError, match="provider mismatch"):
        validate_phase_assignments_against_agents(
            {"reviewer.review": PhaseAssignment(agent="agy-review", provider="openai")},
            agents,
        )

    with pytest.raises(BusinessRuleError, match="not in allowed_models"):
        validate_phase_assignments_against_agents(
            {
                "reviewer.review": PhaseAssignment(
                    agent="agy-review", model="gemini-neon"
                )
            },
            agents,
        )


def test_dynamic_config_use_cases_and_sqlite_persistence():
    with _sqlite_session() as session:
        uow = _SqliteUoW(session)
        repo = PostgresDynamicConfigRepository(session)
        reader = PostgresDynamicConfigReader(session)

        upsert_agent = UpsertAgentConfigUseCase(uow, repo, clock=lambda: 100.0)
        get_config = GetDynamicConfigUseCase(reader)

        with pytest.raises(InvalidApplicationRequestError):
            upsert_agent.execute("bad")  # type: ignore[arg-type]

        stored_agent = upsert_agent.execute(
            UpsertAgentConfigInput(
                agent_id="agy-review",
                runtime="agy",
                provider="google",
                default_model="gemini-4-neon-medium",
                default_effort="medium",
                allowed_models=("gemini-4-neon-medium", "gemini-4-neon-high"),
                enabled=True,
            )
        )
        assert stored_agent.default_model == "gemini-4-neon-medium"

        # Update existing agent
        updated_agent = upsert_agent.execute(
            UpsertAgentConfigInput(
                agent_id="agy-review",
                runtime="agy",
                provider="google",
                default_model="gemini-4-neon-high",
                default_effort="high",
                allowed_models=("gemini-4-neon-medium", "gemini-4-neon-high"),
                enabled=True,
            )
        )
        assert updated_agent.default_model == "gemini-4-neon-high"

        snapshot = get_config.execute()
        assert len(snapshot.agents) == 1
        assert snapshot.agents[0].default_model == "gemini-4-neon-high"


def test_dynamic_config_reader_fails_closed_on_corrupted_row():
    with _sqlite_session() as session:
        session.add(
            AgentConfigRow(
                agent_id="agy-review",
                runtime="agy",
                provider="google",
                default_model="gemini-4-neon-medium",
                default_effort="medium",
                allowed_models="not-json",
                enabled=True,
                updated_at=1.0,
            )
        )
        session.commit()

        reader = PostgresDynamicConfigReader(session)
        with pytest.raises(CorruptedPersistenceDataError):
            reader.list_agents()


def test_create_and_update_task_validate_phase_assignments_against_db_agents():
    with _sqlite_session() as session:
        uow = _SqliteUoW(session)
        dyn_repo = PostgresDynamicConfigRepository(session)
        dyn_reader = PostgresDynamicConfigReader(session)
        UpsertAgentConfigUseCase(uow, dyn_repo, clock=lambda: 50.0).execute(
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
        UpsertAgentConfigUseCase(uow, dyn_repo, clock=lambda: 50.0).execute(
            UpsertAgentConfigInput(
                agent_id="disabled-dev",
                runtime="agy",
                provider="google",
                default_model="gemini-4-hydrogen-medium",
                default_effort="medium",
                allowed_models=("gemini-4-hydrogen-medium",),
                enabled=False,
            )
        )

        backlog_repo = _NoLockBacklogRepository(session)
        create_uc = CreateTaskUseCase(
            uow, backlog_repo, clock=lambda: 100.0, agent_config_reader=dyn_reader
        )
        update_uc = UpdateTaskUseCase(
            uow, backlog_repo, clock=lambda: 200.0, agent_config_reader=dyn_reader
        )

        # Reject invalid model name like "gemini-neon" instead of "gemini-4-neon-medium"
        with pytest.raises(BusinessRuleError, match="not in allowed_models"):
            create_uc.execute(
                CreateTaskInput(
                    task_id="SH-BAD-1",
                    title="Bad model",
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
                            "model": "gemini-neon",
                        }
                    },
                )
            )
        assert backlog_repo.exists("SH-BAD-1") is False

        # Reject disabled agent
        with pytest.raises(BusinessRuleError, match="disabled agent"):
            create_uc.execute(
                CreateTaskInput(
                    task_id="SH-BAD-2",
                    title="Disabled agent",
                    description="Desc",
                    acceptance_criteria=("AC-1",),
                    definition_of_done="DoD",
                    repository=REPOSITORY,
                    requested_effort="medium",
                    risk_level="low",
                    require_verified_effort=True,
                    context_paths=("README.md",),
                    phase_assignments={"dev.code": {"agent": "disabled-dev"}},
                )
            )
        assert backlog_repo.exists("SH-BAD-2") is False

        # Valid create
        created = create_uc.execute(
            CreateTaskInput(
                task_id="SH-OK-1",
                title="Valid",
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
        assert created.task_id == "SH-OK-1"

        # Update with invalid model fails closed and leaves existing record intact
        with pytest.raises(BusinessRuleError, match="not in allowed_models"):
            update_uc.execute(
                UpdateTaskInput(
                    task_id="SH-OK-1",
                    phase_assignments={
                        "reviewer.review": {
                            "agent": "agy-review",
                            "model": "gemini-neon",
                        }
                    },
                )
            )


def test_apply_dynamic_config_overrides_and_resolve_runtime_spec(caplog):
    yaml_agents = (
        _yaml_agent("agy-dev", model="gemini-4-hydrogen-medium", effort="medium"),
        _yaml_agent(
            "agy-review",
            model="gemini-4-neon-medium",
            effort="medium",
            allowed_models=("gemini-4-neon-medium", "gemini-4-neon-high"),
        ),
    )
    yaml_roles = (
        _yaml_role("dev", "code", "agy-dev"),
        _yaml_role("reviewer", "review", "agy-review"),
    )
    db_agents = (
        AgentConfig(
            agent_id="agy-dev",
            runtime="agy",
            provider="google",
            default_model="gemini-4-neon-medium",
            default_effort="high",
            allowed_models=("gemini-4-hydrogen-medium", "gemini-4-neon-medium"),
            enabled=True,
        ),
    )
    merged_agents, merged_roles = apply_dynamic_config_overrides(
        yaml_agents, yaml_roles, db_agents
    )
    merged_by_id = {a.id: a for a in merged_agents}
    assert merged_by_id["agy-dev"].resolved_model == "gemini-4-neon-medium"
    assert merged_by_id["agy-dev"].resolved_effort == "high"
    assert merged_by_id["agy-dev"].image == IMAGE_B
    assert merged_by_id["agy-dev"].credential == "agy-auth"

    # Task without phase_assignments uses YAML roles and the DB-overridden agent.
    task = ReviewTask(
        task_id="SH-05-1B",
        repository=REPOSITORY,
        branch="codex/sh-05-1b",
        base_sha="a" * 40,
        current_head_sha=None,
        requested_effort="medium",
        require_verified_effort=0,
        max_review_rounds=2,
        completed_review_rounds=0,
        status=WorkflowStatus.READY,
        created_at=0.0,
        updated_at=0.0,
        context_paths=(),
        spec_json=json.dumps({}),
    )
    assignment = Mock(context=GetReviewContextOutput(task, 1, 2, None, None, (), ()))
    dev_spec = resolve_task_runtime_spec(
        _worker_settings(), merged_agents, assignment, roles=merged_roles
    )
    assert dev_spec.agent_id == "agy-dev"
    assert dev_spec.model == "gemini-4-neon-medium"
    assert dev_spec.effort == "high"

    review_spec = resolve_phase_runtime_spec(
        spec_json=json.dumps({}),
        agents=merged_agents,
        roles=merged_roles,
        phase_key="reviewer.review",
    )
    assert review_spec.agent_id == "agy-review"
    assert review_spec.model == "gemini-4-neon-medium"

    # Unreferenced DB rows absent from YAML are warned about and skipped.
    merged_agents, _ = apply_dynamic_config_overrides(
        yaml_agents,
        yaml_roles,
        (
            AgentConfig(
                agent_id="ghost-agent",
                runtime="agy",
                provider="google",
                default_model="gemini-4-neon-medium",
                default_effort=None,
                allowed_models=("gemini-4-neon-medium",),
                enabled=True,
            ),
        ),
    )
    assert {agent.id for agent in merged_agents} == {"agy-dev", "agy-review"}
    assert "Skipping orphaned dynamic agent config 'ghost-agent'" in caplog.text

    # Fail-closed when DB violates allowed_providers
    with pytest.raises(RuntimeAdmissionError, match="invalid dynamic agent override"):
        apply_dynamic_config_overrides(
            yaml_agents,
            yaml_roles,
            (
                AgentConfig(
                    agent_id="agy-dev",
                    runtime="agy",
                    provider="openai",
                    default_model="gpt-5.4",
                    default_effort=None,
                    allowed_models=("gpt-5.4",),
                    enabled=True,
                ),
            ),
        )


def test_docker_runtime_allowed_agents_provider_is_lazy(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from agent_workflow.infrastructure.config.resolved_controller import WorkerSettings
    from agent_workflow.infrastructure.runtime import docker_runtime
    from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime
    from agent_workflow.infrastructure.runtime.sandbox import SandboxManager

    monkeypatch.setattr(docker_runtime, "validate_sandbox_state_dir", lambda path: path)

    trusted_image = "sha256:" + "1" * 64
    runtime_image = "sha256:" + "2" * 64
    override_image = "sha256:" + "3" * 64
    config = WorkerSettings(
        repository="builacviet/agent-workflow",
        runtime="codex",
        provider="openai",
        model="gpt-5.4",
        effort="medium",
        trusted_git_image_id=trusted_image,
        agent_runtime_image_id=runtime_image,
        worktrees_root=None,
    )
    calls = 0

    def provider() -> tuple[AgentSettings, ...]:
        nonlocal calls
        calls += 1
        return (
            AgentSettings(
                id="codex-override",
                runtime="codex",
                provider="openai",
                model="gpt-5.4",
                effort="medium",
                enabled=True,
                image=override_image,
                credential="codex-auth",
            ),
        )

    runtime = DockerRuntime(
        config,
        dispatch=Mock(is_pre_launch=Mock(return_value=False), retire_pre_launch=Mock()),
        leadership_guard=lambda: True,
        sandbox=SandboxManager(fence_dir=tmp_path / "fences"),
        allowed_agents_provider=provider,
    )
    assert calls == 0
    runtime.validate_image(override_image)
    assert calls == 1


@pytest.mark.parametrize("risk_level", ["low", "medium", "high"])
def test_snapshot_phase_assignments_prefers_base_slug_and_avoids_conflicts(
    risk_level: str,
) -> None:
    agy_dev = AgentConfig(
        agent_id="agy-dev",
        runtime="agy",
        provider="google",
        default_model="gemini-4-hydrogen-low",
        default_effort="medium",
        allowed_models=(
            "gemini-4-hydrogen-low",
            "gemini-4-hydrogen",
            "gemini-4-neon-low",
            "gemini-4-neon",
        ),
        enabled=True,
    )
    codex_review = AgentConfig(
        agent_id="codex-review",
        runtime="codex",
        provider="openai",
        default_model="gpt-6-luna",
        default_effort="high",
        allowed_models=("gpt-6-luna",),
        enabled=True,
    )
    assignments = snapshot_phase_assignments(
        risk_level=risk_level,
        allowed_write_paths=("src/example.py",),
        agents=(agy_dev, codex_review),
        routing_matrix=tuple(
            RoutingMatrixConfig(
                role, phase, "backend-py", tier, model, effort, 10, bucket
            )
            for role, phase, tier, model, effort, bucket in (
                ("dev", "code", "fast", "gemini-4-hydrogen", "medium", "gemini"),
                ("dev", "code", "standard", "gemini-4-hydrogen", "medium", "gemini"),
                ("dev", "code", "strict", "gemini-4-neon", "medium", "gemini"),
                ("reviewer", "review", "fast", "gpt-6-luna", "medium", "openai"),
                ("reviewer", "review", "standard", "gpt-6-luna", "high", "openai"),
                ("reviewer", "review", "strict", "gpt-6-luna", "high", "openai"),
            )
        ),
    )
    dev = assignments["dev.code"]
    reviewer = assignments["reviewer.review"]

    expected_model = "gemini-4-neon" if risk_level == "high" else "gemini-4-hydrogen"
    assert dev.agent == "agy-dev"
    assert dev.model == expected_model
    assert dev.effort == "medium"
    assert reviewer.provider != dev.provider


def test_snapshot_phase_assignments_never_pairs_suffix_with_conflicting_effort() -> (
    None
):
    agy_only_suffix = AgentConfig(
        agent_id="agy-dev",
        runtime="agy",
        provider="google",
        default_model="gemini-4-hydrogen-low",
        default_effort="medium",
        allowed_models=("gemini-4-hydrogen-low",),
        enabled=True,
    )
    codex_review = AgentConfig(
        agent_id="codex-review",
        runtime="codex",
        provider="openai",
        default_model="gpt-6-luna",
        default_effort="high",
        allowed_models=("gpt-6-luna",),
        enabled=True,
    )
    standard = snapshot_phase_assignments(
        risk_level="medium",
        allowed_write_paths=("src/example.py",),
        agents=(agy_only_suffix, codex_review),
        routing_matrix=(
            RoutingMatrixConfig(
                "dev",
                "code",
                "backend-py",
                "standard",
                "gemini-4-hydrogen",
                "medium",
                10,
                "gemini",
            ),
            RoutingMatrixConfig(
                "reviewer",
                "review",
                "backend-py",
                "standard",
                "gpt-6-luna",
                "high",
                10,
                "openai",
            ),
            RoutingMatrixConfig(
                "dev",
                "code",
                "backend-py",
                "strict",
                "gpt-6-luna",
                "high",
                10,
                "openai",
            ),
            RoutingMatrixConfig(
                "reviewer",
                "review",
                "backend-py",
                "strict",
                "gemini-4-hydrogen",
                "medium",
                10,
                "gemini",
            ),
        ),
    )
    assert standard["dev.code"].model == "gemini-4-hydrogen-low"
    assert standard["dev.code"].effort == "low"

    codex_dev = AgentConfig(
        agent_id="codex-dev",
        runtime="codex",
        provider="openai",
        default_model="gpt-6-luna",
        default_effort="high",
        allowed_models=("gpt-6-luna",),
        enabled=True,
    )
    agy_review_only_suffix = AgentConfig(
        agent_id="agy-review",
        runtime="agy",
        provider="google",
        default_model="gemini-4-hydrogen-low",
        default_effort="medium",
        allowed_models=("gemini-4-hydrogen-low",),
        enabled=True,
    )
    strict_agy_reviewer = snapshot_phase_assignments(
        risk_level="high",
        allowed_write_paths=("src/example.py",),
        agents=(codex_dev, agy_review_only_suffix),
        routing_matrix=(
            RoutingMatrixConfig(
                "dev",
                "code",
                "backend-py",
                "strict",
                "gpt-6-luna",
                "high",
                10,
                "openai",
            ),
            RoutingMatrixConfig(
                "reviewer",
                "review",
                "backend-py",
                "strict",
                "gemini-4-hydrogen",
                "medium",
                10,
                "gemini",
            ),
        ),
    )
    assert strict_agy_reviewer["reviewer.review"].model == "gemini-4-hydrogen-low"
    assert strict_agy_reviewer["reviewer.review"].effort == "low"


def test_routing_matrix_excludes_disabled_agents_and_fails_closed():
    disabled_primary = AgentConfig(
        agent_id="agy-dev",
        runtime="agy",
        provider="google",
        default_model="gemini-4-hydrogen",
        default_effort="medium",
        allowed_models=("gemini-4-hydrogen",),
        enabled=False,
    )
    fallback_dev = AgentConfig(
        agent_id="agy-fallback",
        runtime="agy",
        provider="google",
        default_model="gemini-helium",
        default_effort="medium",
        allowed_models=("gemini-helium",),
        enabled=True,
    )
    reviewer = AgentConfig(
        agent_id="codex-review",
        runtime="codex",
        provider="openai",
        default_model="gpt-6-luna",
        default_effort="medium",
        allowed_models=("gpt-6-luna",),
        enabled=True,
    )
    matrix = (
        RoutingMatrixConfig(
            "dev",
            "code",
            "backend-py",
            "fast",
            "gemini-4-hydrogen",
            "medium",
            10,
            "gemini",
        ),
        RoutingMatrixConfig(
            "dev", "code", "backend-py", "fast", "gemini-helium", "medium", 20, "gemini"
        ),
        RoutingMatrixConfig(
            "reviewer",
            "review",
            "backend-py",
            "fast",
            "gpt-6-luna",
            "medium",
            10,
            "openai",
        ),
    )

    result = snapshot_phase_assignments(
        risk_level="low",
        allowed_write_paths=("src/example.py",),
        agents=(disabled_primary, fallback_dev, reviewer),
        routing_matrix=matrix,
    )
    assert result["dev.code"].agent == "agy-fallback"
    assert result["dev.code"].model == "gemini-helium"

    with pytest.raises(BusinessRuleError, match="missing enabled default agent"):
        snapshot_phase_assignments(
            risk_level="low",
            allowed_write_paths=("src/example.py",),
            agents=(
                disabled_primary,
                AgentConfig(
                    agent_id="agy-fallback",
                    runtime="agy",
                    provider="google",
                    default_model="gemini-helium",
                    default_effort="medium",
                    allowed_models=("gemini-helium",),
                    enabled=False,
                ),
                reviewer,
            ),
            routing_matrix=matrix,
        )


def test_routing_matrix_prefers_distinct_quota_bucket_and_rotates_deterministically():
    agy_gemini = AgentConfig(
        agent_id="agy-gemini",
        runtime="agy",
        provider="google",
        default_model="gemini-4-neon",
        default_effort="medium",
        allowed_models=("gemini-4-neon",),
        enabled=True,
    )
    agy_claude = AgentConfig(
        agent_id="agy-claude",
        runtime="agy",
        provider="google",
        default_model="claude-opus-5-5",
        default_effort="medium",
        allowed_models=("claude-opus-5-5",),
        enabled=True,
    )
    codex = AgentConfig(
        agent_id="codex-dev",
        runtime="codex",
        provider="openai",
        default_model="gpt-6-luna",
        default_effort="high",
        allowed_models=("gpt-6-luna",),
        enabled=True,
    )
    standard_matrix = (
        RoutingMatrixConfig(
            "dev",
            "code",
            "backend-py",
            "standard",
            "gemini-4-neon",
            "medium",
            10,
            "gemini",
        ),
        RoutingMatrixConfig(
            "dev", "code", "backend-py", "standard", "gpt-6-luna", "high", 10, "openai"
        ),
        RoutingMatrixConfig(
            "reviewer",
            "review",
            "backend-py",
            "standard",
            "gemini-4-neon",
            "medium",
            10,
            "gemini",
        ),
        RoutingMatrixConfig(
            "reviewer",
            "review",
            "backend-py",
            "standard",
            "claude-opus-5-5",
            "medium",
            20,
            "claude",
        ),
    )

    # Same provider='google' on agy, distinct quota_bucket ('gemini' vs 'claude') is preferred.
    chosen_standard = snapshot_phase_assignments(
        risk_level="medium",
        allowed_write_paths=("src/example.py",),
        agents=(agy_gemini, agy_claude),
        routing_matrix=standard_matrix,
    )
    assert chosen_standard["dev.code"].agent == "agy-gemini"
    assert chosen_standard["reviewer.review"].agent == "agy-claude"
    assert chosen_standard["reviewer.review"].provider == "google"

    # Strict tier also permits the same provider with distinct quota buckets.
    strict_matrix = (
        RoutingMatrixConfig(
            "dev",
            "code",
            "backend-py",
            "strict",
            "gemini-4-neon",
            "medium",
            10,
            "gemini",
        ),
        RoutingMatrixConfig(
            "reviewer",
            "review",
            "backend-py",
            "strict",
            "claude-opus-5-5",
            "medium",
            10,
            "claude",
        ),
    )
    chosen_strict = snapshot_phase_assignments(
        risk_level="high",
        allowed_write_paths=("src/example.py",),
        agents=(agy_gemini, agy_claude),
        routing_matrix=strict_matrix,
    )
    assert chosen_strict["dev.code"].agent == "agy-gemini"
    assert chosen_strict["reviewer.review"].agent == "agy-claude"
    assert chosen_strict["dev.code"].provider == "google"
    assert chosen_strict["reviewer.review"].provider == "google"

    # Deterministic rotation distributes selections across eligible candidates.
    selected_agents = {
        snapshot_phase_assignments(
            risk_level="medium",
            allowed_write_paths=("src/example.py",),
            agents=(agy_gemini, agy_claude, codex),
            routing_matrix=standard_matrix,
            rotation_key=f"TASK-{idx}",
        )["dev.code"].agent
        for idx in range(20)
    }
    assert selected_agents == {"agy-gemini", "codex-dev"}


def test_list_routing_matrix_fails_closed_on_corrupted_domain_value():
    from agent_workflow.infrastructure.database.models import RoutingMatrixRow

    with _sqlite_session() as session:
        session.add(
            RoutingMatrixRow(
                role="dev",
                phase="code",
                worker_profile="backend-py",
                task_tier="invalid-tier",
                preferred_model="gemini-4-hydrogen",
                preferred_effort="medium",
                priority=10,
                quota_bucket="gemini",
                updated_at=1.0,
            )
        )
        session.commit()

        reader = PostgresDynamicConfigReader(session)
        with pytest.raises(CorruptedPersistenceDataError):
            reader.list_routing_matrix()


def test_repository_upsert_and_delete_routing_matrix():
    with _sqlite_session() as session:
        repo = PostgresDynamicConfigRepository(session)

        entry = RoutingMatrixConfig(
            role="dev",
            phase="code",
            worker_profile="backend-py",
            task_tier="standard",
            preferred_model="gemini-4-hydrogen",
            preferred_effort="medium",
            priority=10,
            quota_bucket="gemini",
        )
        created = repo.upsert_routing_matrix(entry, 100.0)
        assert created.priority == 10
        assert created.updated_at == 100.0

        updated = repo.upsert_routing_matrix(
            RoutingMatrixConfig(
                role="dev",
                phase="code",
                worker_profile="backend-py",
                task_tier="standard",
                preferred_model="gemini-4-hydrogen",
                preferred_effort="high",
                priority=5,
                quota_bucket="google",
            ),
            200.0,
        )
        assert updated.priority == 5
        assert updated.preferred_effort == "high"
        assert updated.quota_bucket == "google"
        assert len(repo.list_routing_matrix()) == 1

        with pytest.raises(BusinessRuleError):
            repo.upsert_routing_matrix(
                RoutingMatrixConfig(
                    role="dev",
                    phase="code",
                    worker_profile="backend-py",
                    task_tier="invalid",
                    preferred_model="gemini-4-hydrogen",
                    preferred_effort=None,
                    priority=10,
                    quota_bucket="gemini",
                ),
                300.0,
            )

        assert (
            repo.delete_routing_matrix(
                role="dev",
                phase="code",
                worker_profile="backend-py",
                task_tier="standard",
                preferred_model="gemini-4-hydrogen",
            )
            is True
        )
        assert (
            repo.delete_routing_matrix(
                role="dev",
                phase="code",
                worker_profile="backend-py",
                task_tier="standard",
                preferred_model="gemini-4-hydrogen",
            )
            is False
        )
        assert repo.list_routing_matrix() == ()


def _runtime_model(**overrides) -> RuntimeModelConfig:
    values = dict(
        runtime="codex",
        model="gpt-6.3-astra",
        provider="openai",
        quota_bucket="openai",
        supported_efforts=("low", "medium", "high", "xhigh"),
        enabled=True,
    )
    return validate_runtime_model_config(**(values | overrides))


@pytest.mark.parametrize(
    "overrides",
    [
        {"runtime": ""},
        {"runtime": " codex"},
        {"runtime": "Codex"},
        {"runtime": "a" * 101},
        {"provider": "open ai"},
        {"provider": None},
        {"quota_bucket": "../openai"},
        {"model": ""},
        {"model": "gpt/6"},
        {"model": "gpt-6\n"},
        {"model": "a" * 201},
        {"supported_efforts": "high"},
        {"supported_efforts": {}},
        {"supported_efforts": ["unknown"]},
        {"supported_efforts": ["high", "high"]},
        {"supported_efforts": [None]},
        {"enabled": 1},
    ],
)
def test_runtime_model_validation_rejects_bad_values_before_writes(overrides):
    with pytest.raises(BusinessRuleError):
        _runtime_model(**overrides)
    repository, uow = Mock(), Mock()
    request = UpsertRuntimeModelInput(
        **(
            dict(
                runtime="codex",
                model="gpt-6.3-astra",
                provider="openai",
                quota_bucket="openai",
                supported_efforts=("high",),
            )
            | overrides
        )
    )
    with pytest.raises(BusinessRuleError):
        UpsertRuntimeModelUseCase(uow, repository).execute(request)
    repository.upsert_runtime_model.assert_not_called()
    uow.commit.assert_not_called()
    assert not uow.mock_calls


def test_runtime_models_are_immutable_and_support_empty_efforts():
    efforts = ["medium"]
    model = _runtime_model(supported_efforts=efforts)
    efforts.append("high")
    assert model.supported_efforts == ("medium",)
    with pytest.raises(FrozenInstanceError):
        model.enabled = False
    assert (
        _runtime_model(runtime="gemini", supported_efforts=()).supported_efforts == ()
    )


def test_runtime_model_crud_use_cases_and_snapshot():
    with _sqlite_session() as session:
        repository = PostgresDynamicConfigRepository(session)
        uow = _SqliteUoW(session)
        upsert = UpsertRuntimeModelUseCase(uow, repository, clock=lambda: 12.5)
        with pytest.raises(InvalidApplicationRequestError):
            upsert.execute({})
        request = UpsertRuntimeModelInput(
            "codex", "gpt-6.3-astra", "openai", "openai", ("high",)
        )
        stored = upsert.execute(request)
        assert stored.updated_at == 12.5
        snapshot = GetDynamicConfigUseCase(
            PostgresDynamicConfigReader(session)
        ).execute()
        assert snapshot.runtime_models == (stored,)
        updated = upsert.execute(replace(request, supported_efforts=(), enabled=False))
        assert not updated.enabled
        assert repository.list_runtime_models() == (updated,)
        delete = DeleteRuntimeModelUseCase(uow, repository)
        assert delete.execute("codex", "gpt-6.3-astra")
        assert not delete.execute("codex", "gpt-6.3-astra")
        assert repository.list_runtime_models() == ()
    repository, uow = Mock(), Mock()
    with pytest.raises(BusinessRuleError):
        DeleteRuntimeModelUseCase(uow, repository).execute("codex", "../invalid")
    assert not repository.mock_calls
    assert not uow.mock_calls


@pytest.mark.parametrize(
    "raw_efforts",
    ['{"high":true}', "null", '["bogus"]', '["high", "high"]', "not-json"],
)
def test_runtime_model_reader_fails_closed_on_corrupt_efforts(raw_efforts):
    with _sqlite_session() as session:
        session.add(
            RuntimeModelRow(
                runtime="codex",
                model="gpt-6.3-astra",
                provider="openai",
                quota_bucket="openai",
                supported_efforts=raw_efforts,
                enabled=True,
                updated_at=0.0,
            )
        )
        session.commit()
        with pytest.raises(CorruptedPersistenceDataError, match="runtime model"):
            PostgresDynamicConfigReader(session).list_runtime_models()


def test_runtime_model_inheritance_restrictions_and_assignment_validation():
    model = _runtime_model()
    other = _runtime_model(model="gpt-6.2-sol")
    agent = AgentConfig("codex-dev", "codex", "openai", model.model, "high", (), True)
    catalog = (
        model,
        other,
        _runtime_model(model="gpt-6.1-terra", enabled=False),
        _runtime_model(runtime="agy", provider="google", model="gemini-helium"),
    )
    assert effective_agent_models(agent, catalog) == (model.model, other.model)
    assert effective_agent_models(
        replace(agent, allowed_models=(other.model,)), catalog
    ) == (other.model,)
    assert effective_agent_models(agent, ()) == ()
    assignment = {
        "dev.code": PhaseAssignment(agent.agent_id, "openai", other.model, "high")
    }
    validate_phase_assignments_against_agents(
        assignment, {agent.agent_id: agent}, catalog
    )
    for bad in (
        replace(other, enabled=False),
        replace(other, provider="google"),
        replace(other, runtime="agy"),
    ):
        with pytest.raises(BusinessRuleError, match="allowed_models"):
            validate_phase_assignments_against_agents(
                assignment, {agent.agent_id: agent}, (model, bad)
            )
    with pytest.raises(BusinessRuleError, match="unsupported effort"):
        validate_phase_assignments_against_agents(
            assignment,
            {agent.agent_id: agent},
            (replace(other, supported_efforts=("low",)),),
        )


def test_routing_matrix_uses_inherited_catalog_efforts_and_quota():
    coder_model = _runtime_model()
    reviewer_model = _runtime_model(
        runtime="agy", provider="google", model="gemini-helium", quota_bucket="gemini"
    )
    coder = AgentConfig(
        "codex-dev", "codex", "openai", coder_model.model, "high", (), True
    )
    reviewer = AgentConfig(
        "agy-review", "agy", "google", reviewer_model.model, "high", (), True
    )
    matrix = (
        RoutingMatrixConfig(
            "dev",
            "code",
            "backend-py",
            "strict",
            coder_model.model,
            "high",
            10,
            "openai",
        ),
        RoutingMatrixConfig(
            "reviewer",
            "review",
            "backend-py",
            "strict",
            reviewer_model.model,
            "high",
            10,
            "gemini",
        ),
    )
    kwargs = dict(
        risk_level="high",
        allowed_write_paths=(),
        agents=(coder, reviewer),
        routing_matrix=matrix,
    )
    result = snapshot_phase_assignments(
        **kwargs, runtime_models=(coder_model, reviewer_model)
    )
    assert result["dev.code"].model == coder_model.model
    assert result["reviewer.review"].provider == "google"
    for bad in (
        replace(coder_model, enabled=False),
        replace(coder_model, quota_bucket="other"),
        replace(coder_model, supported_efforts=("low",)),
    ):
        with pytest.raises(BusinessRuleError):
            snapshot_phase_assignments(**kwargs, runtime_models=(bad, reviewer_model))


def test_dynamic_overlay_allows_new_model_when_default_is_retired():
    model = _runtime_model()
    db_agent = AgentConfig(
        "agy-dev", "codex", "openai", "retired-default", "high", (), True
    )
    yaml_agent = _yaml_agent(
        runtime="codex",
        provider="openai",
        model="retired-default",
        effort="high",
        allowed_models=("retired-default",),
        allowed_providers=("openai",),
    )
    agents, _ = apply_dynamic_config_overrides((yaml_agent,), (), (db_agent,), (model,))
    assert agents[0].allowed_models == (model.model,)
    spec = resolve_phase_runtime_spec(
        spec_json=json.dumps(
            {
                "phase_assignments": {
                    "dev.code": {
                        "agent": "agy-dev",
                        "model": model.model,
                        "effort": "high",
                    }
                }
            }
        ),
        agents=agents,
    )
    assert spec.model == model.model
    with pytest.raises(RuntimeAdmissionError, match="allowed_models"):
        resolve_phase_runtime_spec(
            spec_json=json.dumps(
                {"phase_assignments": {"dev.code": {"agent": "agy-dev"}}}
            ),
            agents=agents,
        )


def test_runtime_models_migration_seed_and_downgrade_on_disposable_sqlite(monkeypatch):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect

    path = (
        Path(__file__).resolve().parents[4]
        / "alembic/versions/pg02q_runtime_models_catalog.py"
    )
    spec = importlib.util.spec_from_file_location("runtime_models_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.down_revision == "pg02p_data_driven_routing_matrix"
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            monkeypatch.setattr(
                migration, "op", Operations(MigrationContext.configure(conn))
            )
            migration.upgrade()
            rows = (
                conn.execute(
                    text(
                        "SELECT runtime, model, provider, quota_bucket, supported_efforts, enabled FROM runtime_models"
                    )
                )
                .mappings()
                .all()
            )
            assert len(rows) == 16
            assert sum(row["runtime"] == "codex" for row in rows) == 7
            assert sum(row["runtime"] == "agy" for row in rows) == 6
            assert sum(row["runtime"] == "gemini" for row in rows) == 3
            assert {row["model"] for row in rows if row["runtime"] == "codex"} == {
                "gpt-6.3-astra",
                "gpt-6.2-sol",
                "gpt-6.1-terra",
                "gpt-6-luna",
                "gpt-6-astra",
                "gpt-6.1-sol",
                "gpt-6-sol",
            }
            for row in rows:
                assert row["enabled"]
                assert row["provider"] == (
                    "openai" if row["runtime"] == "codex" else "google"
                )
                efforts = json.loads(row["supported_efforts"])
                assert (
                    efforts
                    == (
                        {
                            "codex": ["low", "medium", "high", "xhigh"],
                            "agy": ["low", "medium", "high", "xhigh", "max"],
                            "gemini": [],
                        }[row["runtime"]]
                    )
                )
                assert row["quota_bucket"] == (
                    "openai"
                    if row["runtime"] == "codex"
                    else "claude"
                    if row["model"].startswith("claude")
                    else "gemini"
                )
            assert inspect(conn).get_pk_constraint("runtime_models")[
                "constrained_columns"
            ] == ["runtime", "model"]
            assert len(inspect(conn).get_check_constraints("runtime_models")) == 5
            migration.downgrade()
            assert "runtime_models" not in inspect(conn).get_table_names()
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "field", ["runtime", "model", "provider", "quota_bucket", "supported_efforts"]
)
def test_runtime_model_nonempty_constraints_reject_blank_values(field):
    from sqlalchemy.exc import IntegrityError

    values = dict(
        runtime="codex",
        model="gpt-6.3-astra",
        provider="openai",
        quota_bucket="openai",
        supported_efforts='["high"]',
        enabled=True,
        updated_at=0.0,
    )
    values[field] = " "
    with _sqlite_session() as session:
        session.add(RuntimeModelRow(**values))
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


@pytest.mark.parametrize("field", ["runtime", "model", "provider", "quota_bucket"])
def test_runtime_model_reader_rejects_persisted_invalid_slug(field):
    values = dict(
        runtime="codex",
        model="gpt-6.3-astra",
        provider="openai",
        quota_bucket="openai",
        supported_efforts='["high"]',
        enabled=True,
        updated_at=0.0,
    )
    values[field] = "invalid value"
    with _sqlite_session() as session:
        session.add(RuntimeModelRow(**values))
        session.commit()
        with pytest.raises(CorruptedPersistenceDataError):
            PostgresDynamicConfigReader(session).list_runtime_models()


def test_snapshot_phase_assignments_excludes_cross_role_agent_suffixes() -> None:
    agy_dev = AgentConfig(
        agent_id="agy-dev",
        runtime="agy",
        provider="google",
        default_model="gemini-4-neon",
        default_effort="medium",
        allowed_models=("gemini-4-neon",),
        enabled=True,
    )
    agy_review = AgentConfig(
        agent_id="agy-review",
        runtime="agy",
        provider="google",
        default_model="gemini-4-neon",
        default_effort="medium",
        allowed_models=("gemini-4-neon",),
        enabled=True,
    )
    agy_reviewer = AgentConfig(
        agent_id="agy-reviewer",
        runtime="agy",
        provider="google",
        default_model="gemini-4-neon",
        default_effort="medium",
        allowed_models=("gemini-4-neon",),
        enabled=True,
    )
    codex_dev = AgentConfig(
        agent_id="codex-dev",
        runtime="codex",
        provider="openai",
        default_model="gpt-6-luna",
        default_effort="medium",
        allowed_models=("gpt-6-luna",),
        enabled=True,
    )
    codex_coder = AgentConfig(
        agent_id="codex-coder",
        runtime="codex",
        provider="openai",
        default_model="gpt-6-luna",
        default_effort="medium",
        allowed_models=("gpt-6-luna",),
        enabled=True,
    )
    codex_review = AgentConfig(
        agent_id="codex-review",
        runtime="codex",
        provider="openai",
        default_model="gpt-6-luna",
        default_effort="medium",
        allowed_models=("gpt-6-luna",),
        enabled=True,
    )
    matrix = (
        RoutingMatrixConfig(
            "dev",
            "code",
            "backend-py",
            "standard",
            "gemini-4-neon",
            "medium",
            10,
            "gemini",
        ),
        RoutingMatrixConfig(
            "reviewer",
            "review",
            "backend-py",
            "standard",
            "gpt-6-luna",
            "medium",
            10,
            "openai",
        ),
    )
    for idx in range(20):
        assignments = snapshot_phase_assignments(
            risk_level="medium",
            allowed_write_paths=("src/example.py",),
            agents=(
                agy_review,
                agy_reviewer,
                agy_dev,
                codex_dev,
                codex_coder,
                codex_review,
            ),
            routing_matrix=matrix,
            rotation_key=f"SH-CFG-{idx}",
        )
        assert assignments["dev.code"].agent == "agy-dev"
        assert assignments["reviewer.review"].agent == "codex-review"

    neutral_agy = AgentConfig(
        agent_id="agy-general",
        runtime="agy",
        provider="google",
        default_model="gemini-4-neon",
        default_effort="medium",
        allowed_models=("gemini-4-neon",),
        enabled=True,
    )
    neutral_codex = AgentConfig(
        agent_id="codex-general",
        runtime="codex",
        provider="openai",
        default_model="gpt-6-luna",
        default_effort="medium",
        allowed_models=("gpt-6-luna",),
        enabled=True,
    )
    neutral_assignments = snapshot_phase_assignments(
        risk_level="medium",
        allowed_write_paths=("src/example.py",),
        agents=(neutral_agy, neutral_codex),
        routing_matrix=matrix,
        rotation_key="SH-CFG-NEUTRAL",
    )
    assert neutral_assignments["dev.code"].agent == "agy-general"
    assert neutral_assignments["reviewer.review"].agent == "codex-general"


def test_snapshot_phase_assignments_fails_closed_when_no_role_compatible_agent() -> (
    None
):
    matrix = (
        RoutingMatrixConfig(
            "dev",
            "code",
            "backend-py",
            "standard",
            "gemini-4-neon",
            "medium",
            10,
            "gemini",
        ),
        RoutingMatrixConfig(
            "reviewer",
            "review",
            "backend-py",
            "standard",
            "gpt-6-luna",
            "medium",
            10,
            "openai",
        ),
    )
    agy_review_only = AgentConfig(
        agent_id="agy-review",
        runtime="agy",
        provider="google",
        default_model="gemini-4-neon",
        default_effort="medium",
        allowed_models=("gemini-4-neon",),
        enabled=True,
    )
    codex_review = AgentConfig(
        agent_id="codex-review",
        runtime="codex",
        provider="openai",
        default_model="gpt-6-luna",
        default_effort="medium",
        allowed_models=("gpt-6-luna",),
        enabled=True,
    )
    with pytest.raises(
        BusinessRuleError, match="missing enabled default agent for dev.code"
    ):
        snapshot_phase_assignments(
            risk_level="medium",
            allowed_write_paths=("src/example.py",),
            agents=(agy_review_only, codex_review),
            routing_matrix=matrix,
        )

    agy_dev = AgentConfig(
        agent_id="agy-dev",
        runtime="agy",
        provider="google",
        default_model="gemini-4-neon",
        default_effort="medium",
        allowed_models=("gemini-4-neon",),
        enabled=True,
    )
    codex_coder_only = AgentConfig(
        agent_id="codex-coder",
        runtime="codex",
        provider="openai",
        default_model="gpt-6-luna",
        default_effort="medium",
        allowed_models=("gpt-6-luna",),
        enabled=True,
    )
    with pytest.raises(
        BusinessRuleError, match="no enabled routing candidate for reviewer.review"
    ):
        snapshot_phase_assignments(
            risk_level="medium",
            allowed_write_paths=("src/example.py",),
            agents=(agy_dev, codex_coder_only),
            routing_matrix=matrix,
        )


@pytest.fixture
def quota_routing_pool():
    agents = tuple(
        AgentConfig(
            f"{bucket}-{suffix}",
            "codex" if bucket == "openai" else "agy",
            "openai" if bucket == "openai" else "google",
            f"{bucket}-model",
            "medium",
            (f"{bucket}-model",),
            True,
        )
        for bucket in ("openai", "gemini", "claude")
        for suffix in ("dev", "review")
    )
    matrix = tuple(
        RoutingMatrixConfig(
            role,
            phase,
            "backend-py",
            tier,
            f"{bucket}-model",
            "medium",
            priority,
            bucket,
        )
        for tier in ("fast", "standard", "strict")
        for role, phase in (("dev", "code"), ("reviewer", "review"))
        for bucket, priority in (("openai", 10), ("gemini", 49), ("claude", 50))
    )
    return agents, matrix


@pytest.mark.parametrize("risk_level", ["low", "medium", "high"])
def test_routing_rejects_same_bucket_even_with_different_providers(
    quota_routing_pool, risk_level
):
    agents, matrix = quota_routing_pool
    agents = tuple(
        agent for agent in agents if agent.agent_id in ("openai-dev", "gemini-review")
    )
    matrix = tuple(replace(route, quota_bucket="shared") for route in matrix)
    with pytest.raises(BusinessRuleError, match="cross-bucket"):
        snapshot_phase_assignments(
            risk_level=risk_level,
            allowed_write_paths=(),
            agents=agents,
            routing_matrix=matrix,
            rotation_key="SAME-BUCKET",
        )


@pytest.mark.parametrize("dev_bucket", ["claude", "gemini"])
def test_strict_routing_allows_agy_cross_bucket_in_both_directions(
    quota_routing_pool, dev_bucket
):
    agents, matrix = quota_routing_pool
    reviewer_bucket = "gemini" if dev_bucket == "claude" else "claude"
    agents = tuple(
        agent
        for agent in agents
        if agent.agent_id in (f"{dev_bucket}-dev", f"{reviewer_bucket}-review")
    )
    result = snapshot_phase_assignments(
        risk_level="high", allowed_write_paths=(), agents=agents, routing_matrix=matrix
    )
    assert result["dev.code"].agent == f"{dev_bucket}-dev"
    assert result["reviewer.review"].agent == f"{reviewer_bucket}-review"
    assert result["dev.code"].provider == result["reviewer.review"].provider == "google"


@pytest.mark.parametrize("viable_priority", [20, 50])
def test_routing_backtracks_to_pairable_dev_before_selecting_priority_band(
    quota_routing_pool, viable_priority
):
    agents, matrix = quota_routing_pool
    agents = tuple(
        replace(
            agent,
            enabled=agent.agent_id in ("openai-dev", "gemini-dev", "openai-review"),
        )
        for agent in agents
    )
    matrix = tuple(
        replace(route, priority=viable_priority)
        if route.role == "dev" and route.quota_bucket == "gemini"
        else route
        for route in matrix
    )
    for idx in range(20):
        result = snapshot_phase_assignments(
            risk_level="low",
            allowed_write_paths=(),
            agents=agents,
            routing_matrix=matrix,
            rotation_key=f"BACKTRACK-{idx}",
        )
        assert result["dev.code"].agent == "gemini-dev"
        assert result["reviewer.review"].agent == "openai-review"


@pytest.mark.parametrize("role,phase", [("dev", "code"), ("reviewer", "review")])
def test_routing_rotates_active_priorities_and_uses_fallback_only_when_needed(
    quota_routing_pool, role, phase
):
    agents, matrix = quota_routing_pool
    # The other role uses a separate bucket, leaving both active priorities and
    # the priority=50 fallback eligible for the role under test.
    matrix = tuple(
        replace(route, quota_bucket="independent") if route.role != role else route
        for route in matrix
    )
    selected = set()
    for idx in range(60):
        kwargs = dict(
            risk_level="medium",
            allowed_write_paths=(),
            agents=agents,
            routing_matrix=matrix,
            rotation_key=f"ROTATE-{idx}",
        )
        result = snapshot_phase_assignments(**kwargs)
        assert snapshot_phase_assignments(**kwargs) == result
        assert (
            snapshot_phase_assignments(
                **{**kwargs, "agents": agents[::-1], "routing_matrix": matrix[::-1]}
            )
            == result
        )
        selected.add(result[f"{role}.{phase}"].agent)
    suffix = "dev" if role == "dev" else "review"
    assert selected == {f"openai-{suffix}", f"gemini-{suffix}"}

    disabled_active = tuple(
        replace(agent, enabled=False)
        if agent.agent_id in (f"openai-{suffix}", f"gemini-{suffix}")
        else agent
        for agent in agents
    )
    fallback = snapshot_phase_assignments(
        risk_level="medium",
        allowed_write_paths=(),
        agents=disabled_active,
        routing_matrix=matrix,
        rotation_key="FALLBACK",
    )
    assert fallback[f"{role}.{phase}"].agent == f"claude-{suffix}"
