"""Unit tests for SH-05-1B dynamic agent/role config, DB validation, and Controller overrides."""

from __future__ import annotations

import json
from contextlib import contextmanager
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
    UpsertRoleRoutingInput,
)
from agent_workflow.application.runtime.use_cases.dynamic_config import (
    GetDynamicConfigUseCase,
    UpsertAgentConfigUseCase,
    UpsertRoleRoutingUseCase,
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
    RoleRoutingConfig,
    RoutingMatrixConfig,
    snapshot_phase_assignments,
    validate_agent_config,
    validate_phase_assignments_against_agents,
    validate_role_routing,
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
    RoleRoutingRow,
    RoutingMatrixRow,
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
            RoleRoutingRow.__table__,
            RoutingMatrixRow.__table__,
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


def test_domain_validate_agent_config_and_role_routing_rejects_invalid():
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

    with pytest.raises(BusinessRuleError, match="allowed_models must not be empty"):
        validate_agent_config(
            agent_id="agy-review",
            runtime="agy",
            provider="google",
            default_model="gemini-4-neon-medium",
            default_effort=None,
            allowed_models=(),
            enabled=True,
        )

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

    routing = validate_role_routing(
        role="reviewer", phase="review", default_agent="agy-review"
    )
    assert routing.default_agent == "agy-review"

    with pytest.raises(BusinessRuleError, match="role must be a valid slug name"):
        validate_role_routing(
            role="INVALID", phase="review", default_agent="agy-review"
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
        upsert_role = UpsertRoleRoutingUseCase(uow, repo, clock=lambda: 101.0)
        get_config = GetDynamicConfigUseCase(reader)

        with pytest.raises(InvalidApplicationRequestError):
            upsert_agent.execute("bad")  # type: ignore[arg-type]

        with pytest.raises(BusinessRuleError, match="unknown default_agent"):
            upsert_role.execute(
                UpsertRoleRoutingInput(
                    role="reviewer", phase="review", default_agent="agy-review"
                )
            )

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

        stored_role = upsert_role.execute(
            UpsertRoleRoutingInput(
                role="reviewer", phase="review", default_agent="agy-review"
            )
        )
        assert stored_role.default_agent == "agy-review"

        snapshot = get_config.execute()
        assert len(snapshot.agents) == 1
        assert snapshot.agents[0].default_model == "gemini-4-neon-high"
        assert len(snapshot.role_routing) == 1
        assert snapshot.role_routing[0].default_agent == "agy-review"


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
    db_roles = (
        RoleRoutingConfig(
            role="reviewer",
            phase="review",
            default_agent="agy-dev",
        ),
    )

    merged_agents, merged_roles = apply_dynamic_config_overrides(
        yaml_agents, yaml_roles, db_agents, db_roles
    )
    merged_by_id = {a.id: a for a in merged_agents}
    assert merged_by_id["agy-dev"].resolved_model == "gemini-4-neon-medium"
    assert merged_by_id["agy-dev"].resolved_effort == "high"
    assert merged_by_id["agy-dev"].image == IMAGE_B
    assert merged_by_id["agy-dev"].credential == "agy-auth"

    # Task without phase_assignments uses role_routing + DB-overridden agent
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
    assert review_spec.agent_id == "agy-dev"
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
        (),
    )
    assert {agent.id for agent in merged_agents} == {"agy-dev", "agy-review"}
    assert "Skipping orphaned dynamic agent config 'ghost-agent'" in caplog.text

    # Active role routing references still fail closed.
    with pytest.raises(RuntimeAdmissionError, match="references unknown agent"):
        apply_dynamic_config_overrides(
            yaml_agents,
            yaml_roles,
            (),
            (RoleRoutingConfig(role="dev", phase="code", default_agent="ghost-agent"),),
        )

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
            (),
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
    roles = (
        RoleRoutingConfig(role="dev", phase="code", default_agent="agy-dev"),
        RoleRoutingConfig(
            role="reviewer", phase="review", default_agent="codex-review"
        ),
    )

    assignments = snapshot_phase_assignments(
        risk_level=risk_level,
        allowed_write_paths=("src/example.py",),
        agents=(agy_dev, codex_review),
        role_routing=roles,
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
    roles = (
        RoleRoutingConfig(role="dev", phase="code", default_agent="agy-dev"),
        RoleRoutingConfig(
            role="reviewer", phase="review", default_agent="codex-review"
        ),
    )

    standard = snapshot_phase_assignments(
        risk_level="medium",
        allowed_write_paths=("src/example.py",),
        agents=(agy_only_suffix, codex_review),
        role_routing=roles,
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

    strict_agy_reviewer = snapshot_phase_assignments(
        risk_level="high",
        allowed_write_paths=("src/example.py",),
        agents=(codex_review, agy_only_suffix),
        role_routing=(
            RoleRoutingConfig(role="dev", phase="code", default_agent="codex-review"),
            RoleRoutingConfig(role="reviewer", phase="review", default_agent="agy-dev"),
        ),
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
        role_routing=(),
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
            role_routing=(),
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
        role_routing=(),
        routing_matrix=standard_matrix,
    )
    assert chosen_standard["dev.code"].agent == "agy-gemini"
    assert chosen_standard["reviewer.review"].agent == "agy-claude"
    assert chosen_standard["reviewer.review"].provider == "google"

    # Strict tier enforces distinct provider even when quota_bucket differs.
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
    with pytest.raises(BusinessRuleError, match="cross-provider reviewer"):
        snapshot_phase_assignments(
            risk_level="high",
            allowed_write_paths=("src/example.py",),
            agents=(agy_gemini, agy_claude),
            role_routing=(),
            routing_matrix=strict_matrix,
        )

    # Deterministic rotation distributes selections across eligible candidates.
    selected_agents = {
        snapshot_phase_assignments(
            risk_level="medium",
            allowed_write_paths=("src/example.py",),
            agents=(agy_gemini, agy_claude, codex),
            role_routing=(),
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
