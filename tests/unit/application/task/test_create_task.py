"""Unit tests for CreateTaskUseCase."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

import pytest

from agent_workflow.application.task.backlog_dtos import (
    CreateTaskInput,
    TaskBacklogRecord,
)
from agent_workflow.application.task.use_cases.create_task import CreateTaskUseCase
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RoutingMatrixConfig,
    RuntimeModelConfig,
    validate_agent_config,
)
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.backlog import PhaseAssignment

REPO = "builacviet/agent-workflow"
BASE_SHA = "19acc287ffd3b98f3f8f040870750ddc30ae0ffa"


class FakeUoW:
    def __init__(self) -> None:
        self.committed = 0

    def __enter__(self) -> FakeUoW:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def commit(self) -> None:
        self.committed += 1

    def rollback(self) -> None:
        return None


class InMemoryBacklogRepo:
    def __init__(self) -> None:
        self.tasks: dict[str, TaskBacklogRecord] = {}
        self.events: list[tuple[str, str | None, str, str]] = []
        self.locks = 0

    def acquire_backlog_lock(self) -> None:
        self.locks += 1

    def exists(self, task_id: str) -> bool:
        return task_id in self.tasks

    def get_for_update(self, task_id: str) -> TaskBacklogRecord | None:
        return self.tasks.get(task_id)

    def existing_task_ids(self, task_ids: Sequence[str]) -> frozenset[str]:
        return frozenset(tid for tid in task_ids if tid in self.tasks)

    def list_parent_links(self) -> dict[str, str | None]:
        return {tid: rec.parent_task_id for tid, rec in self.tasks.items()}

    def list_dependency_edges(self) -> dict[str, tuple[str, ...]]:
        return {
            tid: rec.depends_on for tid, rec in self.tasks.items() if rec.depends_on
        }

    def get_task_statuses(self, task_ids: Sequence[str]) -> dict[str, WorkflowStatus]:
        return {tid: self.tasks[tid].status for tid in task_ids if tid in self.tasks}

    def create(self, record: TaskBacklogRecord, event_action: str, now: float) -> None:
        self.tasks[record.task_id] = record
        self.events.append((record.task_id, None, record.status.value, event_action))

    def update(
        self,
        record: TaskBacklogRecord,
        previous_status: WorkflowStatus,
        event_action: str,
        now: float,
    ) -> None:
        self.tasks[record.task_id] = record
        self.events.append(
            (
                record.task_id,
                previous_status.value,
                record.status.value,
                event_action,
            )
        )


class FakeDynamicConfigReader:
    def __init__(self, agents: tuple[AgentConfig, ...]) -> None:
        self.runtime_models = ()
        self.agents = {agent.agent_id: agent for agent in agents}
        self.matrix = tuple(
            RoutingMatrixConfig(
                role, phase, "backend-py", tier, model, "medium", priority, bucket
            )
            for role, phase, tier, model, priority, bucket in (
                ("dev", "code", "fast", "gemini", 10, "gemini"),
                ("dev", "code", "fast", "gpt-6-luna", 20, "openai"),
                ("dev", "code", "standard", "gemini", 10, "gemini"),
                ("dev", "code", "standard", "gpt-6-luna", 20, "openai"),
                ("dev", "code", "strict", "gemini", 10, "gemini"),
                ("dev", "code", "strict", "gpt-6-luna", 20, "openai"),
                ("reviewer", "review", "fast", "gpt-6-luna", 10, "openai"),
                ("reviewer", "review", "fast", "gemini", 20, "gemini"),
                ("reviewer", "review", "standard", "gpt-6-luna", 10, "openai"),
                ("reviewer", "review", "standard", "gemini", 20, "gemini"),
                ("reviewer", "review", "strict", "gpt-6-luna", 10, "openai"),
                ("reviewer", "review", "strict", "gemini", 20, "gemini"),
            )
        )

    def list_agents(self) -> tuple[AgentConfig, ...]:
        return tuple(self.agents.values())

    def get_agents_by_ids(self, ids: Sequence[str]) -> dict[str, AgentConfig]:
        return {
            agent_id: self.agents[agent_id]
            for agent_id in ids
            if agent_id in self.agents
        }

    def list_runtime_models(self):
        return self.runtime_models

    def list_routing_matrix(self) -> tuple[RoutingMatrixConfig, ...]:
        return self.matrix


def _agent(
    agent_id: str, provider: str, model: str, *, enabled: bool = True
) -> AgentConfig:
    return validate_agent_config(
        agent_id=agent_id,
        runtime="agy" if provider == "google" else "codex",
        provider=provider,
        default_model=model,
        default_effort="medium",
        allowed_models=(model,),
        enabled=enabled,
    )


def _create_input(**overrides: object) -> CreateTaskInput:
    base: dict[str, object] = {
        "task_id": "SH-01",
        "title": "Backlog",
        "description": "Implement task backlog",
        "acceptance_criteria": ("AC-01",),
        "definition_of_done": "Checks pass",
        "repository": REPO,
        "requested_effort": "medium",
        "risk_level": "medium",
        "require_verified_effort": True,
        "context_paths": ("src/agent_workflow/domain/states.py",),
        "allowed_write_paths": ("src/agent_workflow/domain/states.py",),
    }
    base.update(overrides)
    return CreateTaskInput(**base)  # type: ignore[arg-type]


def test_create_draft_task_allows_missing_branch_and_base_sha():
    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 100.0)

    draft = create_uc.execute(_create_input(branch=None, base_sha=None))
    assert draft.status == WorkflowStatus.DRAFT
    assert draft.priority == 100
    assert draft.branch is None
    assert draft.base_sha is None
    assert draft.dependencies_met is True
    assert draft.allowed_write_paths == ("src/agent_workflow/domain/states.py",)
    assert uow.committed == 1
    assert repo.locks == 1


def test_create_returns_write_path_suggestions_and_protected_warning(
    tmp_path, monkeypatch
):
    source = tmp_path / "src/pkg"
    source.mkdir(parents=True)
    (source / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source / "consumer.py").write_text(
        "from pkg.core import VALUE\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    result = CreateTaskUseCase(FakeUoW(), InMemoryBacklogRepo()).execute(
        _create_input(
            context_paths=(),
            allowed_write_paths=("src/pkg/core.py", "docs/architecture.md"),
            allow_protected_paths=True,
        )
    )

    assert "src/pkg/consumer.py" in result.suggested_missing_paths
    assert "docs/architecture.md" in result.protected_paths_warning


def test_create_task_rejects_protected_paths_without_allow_protected_paths():
    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    create_uc = CreateTaskUseCase(uow, repo)

    with pytest.raises(BusinessRuleError, match=r"docs/roles"):
        create_uc.execute(
            _create_input(
                allowed_write_paths=(
                    "src/agent_workflow/domain/states.py",
                    "docs/roles/",
                ),
                allow_protected_paths=False,
            )
        )

    assert uow.committed == 0
    assert "SH-01" not in repo.tasks


def test_create_task_authorize_immediately_validates_contract():
    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 100.0)

    with pytest.raises(BusinessRuleError, match="branch is required"):
        create_uc.execute(_create_input(authorize=True))

    created = create_uc.execute(
        _create_input(branch="codex/sh-01", base_sha=BASE_SHA, authorize=True)
    )
    assert created.status == WorkflowStatus.READY


def test_authorize_snapshots_tier_assignments_but_draft_stays_empty():
    reader = FakeDynamicConfigReader(
        (
            _agent("agy-dev", "google", "gemini-4-hydrogen"),
            _agent("codex-review", "openai", "gpt-6-luna"),
        )
    )
    draft_repo = InMemoryBacklogRepo()
    CreateTaskUseCase(FakeUoW(), draft_repo, agent_config_reader=reader).execute(
        _create_input()
    )
    assert draft_repo.tasks["SH-01"].phase_assignments == {}

    authorized = CreateTaskUseCase(
        FakeUoW(), InMemoryBacklogRepo(), agent_config_reader=reader
    ).execute(_create_input(branch="codex/sh-01", base_sha=BASE_SHA, authorize=True))
    assert authorized.phase_assignments == {
        "dev.code": PhaseAssignment("agy-dev", "google", "gemini-4-hydrogen", "medium"),
        "reviewer.review": PhaseAssignment(
            "codex-review", "openai", "gpt-6-luna", "medium"
        ),
    }


@pytest.mark.parametrize("path", ("alembic/versions/1.py", "contracts/task.json"))
def test_authorize_protected_paths_promotes_to_strict_and_requires_cross_provider(path):
    reader = FakeDynamicConfigReader(
        (
            _agent("agy-dev", "google", "gemini-4-neon"),
            _agent("codex-review", "openai", "gpt-6-luna"),
        )
    )
    result = CreateTaskUseCase(
        FakeUoW(), InMemoryBacklogRepo(), agent_config_reader=reader
    ).execute(
        _create_input(
            risk_level="low",
            allowed_write_paths=(path,),
            allow_protected_paths=True,
            branch="codex/sh-01",
            base_sha=BASE_SHA,
            authorize=True,
        )
    )
    assert result.phase_assignments["dev.code"].model == "gemini-4-neon"
    assert result.phase_assignments["reviewer.review"].provider == "openai"


def test_authorize_preserves_explicit_phase_and_snapshots_remaining_phase():
    reader = FakeDynamicConfigReader(
        (
            _agent("agy-dev", "google", "gemini-4-hydrogen"),
            _agent("codex-review", "openai", "gpt-6-luna"),
        )
    )
    explicit = PhaseAssignment("agy-dev", "google", "gemini-4-hydrogen", "low")
    result = CreateTaskUseCase(
        FakeUoW(), InMemoryBacklogRepo(), agent_config_reader=reader
    ).execute(
        _create_input(
            phase_assignments={"dev.code": explicit},
            branch="codex/sh-01",
            base_sha=BASE_SHA,
            authorize=True,
        )
    )
    assert result.phase_assignments["dev.code"] == explicit
    assert result.phase_assignments["reviewer.review"].provider == "openai"


def test_strict_tier_explicit_coder_override_selects_cross_provider_reviewer():
    reader = FakeDynamicConfigReader(
        (
            _agent("agy-dev", "google", "gemini-4-neon"),
            _agent("codex-review", "openai", "gpt-6-luna"),
        )
    )
    explicit = PhaseAssignment("codex-review", "openai", "gpt-6-luna", "high")

    result = CreateTaskUseCase(
        FakeUoW(), InMemoryBacklogRepo(), agent_config_reader=reader
    ).execute(
        _create_input(
            phase_assignments={"dev.code": explicit},
            risk_level="high",
            branch="codex/sh-01",
            base_sha=BASE_SHA,
            authorize=True,
        )
    )

    assert result.phase_assignments["dev.code"] == explicit
    assert result.phase_assignments["reviewer.review"].provider == "google"


def test_strict_tier_replaces_default_reviewer_for_explicit_coder_provider():
    reader = FakeDynamicConfigReader(
        (
            _agent("agy-dev", "google", "gemini-4-neon"),
            _agent("agy-review", "google", "gemini-4-neon"),
            _agent("codex-review", "openai", "gpt-6-luna"),
        )
    )
    explicit = PhaseAssignment("agy-dev", "google", "gemini-4-neon", "high")

    result = CreateTaskUseCase(
        FakeUoW(), InMemoryBacklogRepo(), agent_config_reader=reader
    ).execute(
        _create_input(
            phase_assignments={"dev.code": explicit},
            risk_level="high",
            branch="codex/sh-01",
            base_sha=BASE_SHA,
            authorize=True,
        )
    )

    assert result.phase_assignments["dev.code"] == explicit
    assert result.phase_assignments["reviewer.review"].provider == "openai"


def test_strict_tier_rejects_explicit_same_provider_reviewer():
    reader = FakeDynamicConfigReader(
        (
            _agent("agy-dev", "google", "gemini-4-neon"),
            _agent("agy-review", "google", "gemini-4-neon"),
            _agent("codex-review", "openai", "gpt-6-luna"),
        )
    )

    with pytest.raises(BusinessRuleError, match="cross-provider reviewer"):
        CreateTaskUseCase(
            FakeUoW(), InMemoryBacklogRepo(), agent_config_reader=reader
        ).execute(
            _create_input(
                phase_assignments={
                    "dev.code": PhaseAssignment(
                        "agy-dev", "google", "gemini-4-neon", "high"
                    ),
                    "reviewer.review": PhaseAssignment(
                        "agy-review", "google", "gemini-4-neon", "high"
                    ),
                },
                risk_level="high",
                branch="codex/sh-01",
                base_sha=BASE_SHA,
                authorize=True,
            )
        )


def test_strict_tier_rejects_when_no_cross_bucket_reviewer_is_available():
    reader = FakeDynamicConfigReader(
        (
            _agent("agy-dev", "google", "gemini-4-neon"),
            _agent("agy-review", "google", "gemini-4-neon"),
        )
    )

    with pytest.raises(BusinessRuleError, match="cross-bucket"):
        CreateTaskUseCase(
            FakeUoW(), InMemoryBacklogRepo(), agent_config_reader=reader
        ).execute(
            _create_input(
                risk_level="high",
                branch="codex/sh-01",
                base_sha=BASE_SHA,
                authorize=True,
            )
        )


@pytest.mark.parametrize(
    "agents",
    (
        (),
        (_agent("agy-dev", "google", "gemini-4-neon", enabled=False),),
    ),
)
def test_authorize_fails_closed_without_enabled_required_coder(agents):
    reader = FakeDynamicConfigReader(agents)

    with pytest.raises(BusinessRuleError, match="missing enabled default agent"):
        CreateTaskUseCase(
            FakeUoW(), InMemoryBacklogRepo(), agent_config_reader=reader
        ).execute(
            _create_input(
                risk_level="high",
                branch="codex/sh-01",
                base_sha=BASE_SHA,
                authorize=True,
            )
        )


def test_create_task_rejects_duplicate_and_missing_references():
    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 100.0)

    create_uc.execute(_create_input(task_id="T-1"))
    with pytest.raises(BusinessRuleError, match="already exists"):
        create_uc.execute(_create_input(task_id="T-1"))

    with pytest.raises(BusinessRuleError, match="does not exist"):
        create_uc.execute(_create_input(task_id="T-2", parent_task_id="MISSING"))

    with pytest.raises(BusinessRuleError, match="does not exist"):
        create_uc.execute(_create_input(task_id="T-2", depends_on=("MISSING",)))


def test_create_with_unmerged_dependencies_rejects_non_null_base_sha():
    from dataclasses import replace

    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 100.0)
    create_uc.execute(_create_input(task_id="P-1"))

    with pytest.raises(
        BusinessRuleError,
        match="base_sha must be null while dependencies are not merged",
    ):
        create_uc.execute(
            _create_input(task_id="C-1", depends_on=("P-1",), base_sha=BASE_SHA)
        )
    assert "C-1" not in repo.tasks

    repo.tasks["P-1"] = replace(repo.tasks["P-1"], status=WorkflowStatus.MERGED)
    created = create_uc.execute(
        _create_input(task_id="C-1", depends_on=("P-1",), base_sha=BASE_SHA)
    )
    assert created.base_sha == BASE_SHA
    assert repo.tasks["C-1"].base_sha == BASE_SHA


def test_create_task_authorize_routes_to_queued_when_dependencies_unmerged():
    from dataclasses import replace

    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 100.0)

    # Parent P1 starts in READY (unmerged).
    create_uc.execute(
        _create_input(
            task_id="P-1", branch="codex/p1", base_sha=BASE_SHA, authorize=True
        )
    )
    # Parent P2 is MERGED.
    create_uc.execute(
        _create_input(
            task_id="P-2", branch="codex/p2", base_sha=BASE_SHA, authorize=True
        )
    )
    repo.tasks["P-2"] = replace(repo.tasks["P-2"], status=WorkflowStatus.MERGED)

    # Unmerged dep requires valid branch, rejects missing branch or invalid contract.
    with pytest.raises(BusinessRuleError, match="branch is required"):
        create_uc.execute(
            _create_input(
                task_id="C-BAD-BRANCH",
                depends_on=("P-1",),
                branch=None,
                base_sha=None,
                authorize=True,
            )
        )
    with pytest.raises(BusinessRuleError, match="context_paths"):
        create_uc.execute(
            _create_input(
                task_id="C-BAD-CTX",
                depends_on=("P-1",),
                branch="codex/c-bad",
                base_sha=None,
                context_paths=(),
                authorize=True,
            )
        )

    # Mixed MERGED + unmerged dep -> QUEUED with base_sha=None allowed.
    queued = create_uc.execute(
        _create_input(
            task_id="C-1",
            depends_on=("P-1", "P-2"),
            branch="codex/c1",
            base_sha=None,
            authorize=True,
        )
    )
    assert queued.status == WorkflowStatus.QUEUED
    assert queued.base_sha is None
    assert queued.branch == "codex/c1"
    assert queued.dependencies_met is False
    assert repo.events[-1] == ("C-1", None, "QUEUED", "TASK_QUEUED")

    queued_merged = create_uc.execute(
        _create_input(
            task_id="C-QUEUED",
            depends_on=("P-2",),
            branch="codex/c-queued",
            base_sha=None,
            authorize=True,
        )
    )
    assert queued_merged.status == WorkflowStatus.READY
    assert queued_merged.dependencies_met is True
    ready = create_uc.execute(
        _create_input(
            task_id="C-2",
            depends_on=("P-2",),
            branch="codex/c2",
            base_sha=BASE_SHA,
            authorize=True,
        )
    )
    assert ready.status == WorkflowStatus.READY
    assert ready.base_sha == BASE_SHA
    assert ready.dependencies_met is True
    assert repo.events[-1] == ("C-2", None, "READY", "TASK_AUTHORIZED")


def test_independent_authorized_task_without_base_sha_is_queued():
    repo = InMemoryBacklogRepo()
    result = CreateTaskUseCase(FakeUoW(), repo).execute(
        _create_input(branch="codex/queued", authorize=True)
    )
    assert result.status == WorkflowStatus.READY
    assert result.base_sha is None
    assert repo.events[-1][-1] == "TASK_AUTHORIZED"


def test_strict_tier_resolves_none_providers_from_db_before_cross_provider_check():
    reader = FakeDynamicConfigReader(
        (
            _agent("agy-dev", "google", "gemini-4-neon"),
            _agent("codex-review", "openai", "gpt-6-luna"),
        )
    )

    result = CreateTaskUseCase(
        FakeUoW(), InMemoryBacklogRepo(), agent_config_reader=reader
    ).execute(
        _create_input(
            phase_assignments={
                "dev.code": PhaseAssignment("agy-dev", None, "gemini-4-neon", "medium"),
                "reviewer.review": PhaseAssignment(
                    "codex-review", None, "gpt-6-luna", "medium"
                ),
            },
            risk_level="high",
            branch="task/strict-none-provider",
            base_sha=BASE_SHA,
            authorize=True,
        )
    )

    assert result.phase_assignments["dev.code"].provider == "google"
    assert result.phase_assignments["reviewer.review"].provider == "openai"

    with pytest.raises(BusinessRuleError, match="cross-bucket"):
        CreateTaskUseCase(
            FakeUoW(),
            InMemoryBacklogRepo(),
            agent_config_reader=FakeDynamicConfigReader(
                (
                    _agent("agy-dev", "google", "gemini-4-neon"),
                    _agent("agy-review", "google", "gemini-4-neon"),
                )
            ),
        ).execute(
            _create_input(
                phase_assignments={
                    "dev.code": PhaseAssignment(
                        "agy-dev", None, "gemini-4-neon", "medium"
                    ),
                    "reviewer.review": PhaseAssignment(
                        "agy-review", None, "gemini-4-neon", "medium"
                    ),
                },
                risk_level="high",
                branch="task/strict-same-provider",
                base_sha=BASE_SHA,
                authorize=True,
            )
        )


def test_create_authorization_inherits_runtime_models_and_rejects_disabled_model():
    reader = FakeDynamicConfigReader(
        (
            replace(_agent("agy-dev", "google", "gemini-helium"), allowed_models=()),
            replace(
                _agent("codex-review", "openai", "gpt-6.3-astra"), allowed_models=()
            ),
        )
    )
    reader.runtime_models = (
        RuntimeModelConfig("agy", "gemini-helium", "google", "gemini", ("medium",)),
        RuntimeModelConfig("codex", "gpt-6.3-astra", "openai", "openai", ("medium",)),
    )
    reader.matrix = (
        RoutingMatrixConfig(
            "dev",
            "code",
            "backend-py",
            "standard",
            "gemini-helium",
            "medium",
            10,
            "gemini",
        ),
        RoutingMatrixConfig(
            "reviewer",
            "review",
            "backend-py",
            "standard",
            "gpt-6.3-astra",
            "medium",
            10,
            "openai",
        ),
    )
    uow, repo = FakeUoW(), InMemoryBacklogRepo()
    use_case = CreateTaskUseCase(uow, repo, agent_config_reader=reader)
    result = use_case.execute(
        _create_input(task_id="CATALOG-OK", branch="task/catalog-ok", authorize=True)
    )
    assert result.phase_assignments["dev.code"].model == "gemini-helium"
    assert result.phase_assignments["reviewer.review"].model == "gpt-6.3-astra"
    reader.runtime_models = (
        replace(reader.runtime_models[0], enabled=False),
        reader.runtime_models[1],
    )
    commits = uow.committed
    with pytest.raises(BusinessRuleError):
        use_case.execute(
            _create_input(
                task_id="CATALOG-DISABLED",
                branch="task/catalog-disabled",
                authorize=True,
            )
        )
    assert uow.committed == commits
    assert "CATALOG-DISABLED" not in repo.tasks


def test_authorize_never_selects_cross_role_agents_when_sharing_model():
    reader = FakeDynamicConfigReader(
        (
            _agent("agy-review", "google", "gemini-4-neon"),
            _agent("agy-reviewer", "google", "gemini-4-neon"),
            _agent("agy-dev", "google", "gemini-4-neon"),
            _agent("codex-dev", "openai", "gpt-6-luna"),
            _agent("codex-coder", "openai", "gpt-6-luna"),
            _agent("codex-review", "openai", "gpt-6-luna"),
        )
    )
    for idx in range(15):
        task_id = f"SH-ROLE-{idx}"
        result = CreateTaskUseCase(
            FakeUoW(), InMemoryBacklogRepo(), agent_config_reader=reader
        ).execute(
            _create_input(
                task_id=task_id,
                risk_level="high",
                branch=f"task/{task_id.lower()}",
                base_sha=BASE_SHA,
                authorize=True,
            )
        )
        coder = result.phase_assignments["dev.code"]
        reviewer = result.phase_assignments["reviewer.review"]
        assert coder.agent in {"agy-dev", "codex-dev", "codex-coder"}
        assert reviewer.agent in {"agy-review", "agy-reviewer", "codex-review"}
        assert coder.provider != reviewer.provider

    only_review_for_dev = FakeDynamicConfigReader(
        (
            _agent("agy-review", "google", "gemini-4-neon"),
            _agent("codex-review", "openai", "gpt-6-luna"),
        )
    )
    uow, repo = FakeUoW(), InMemoryBacklogRepo()
    with pytest.raises(
        BusinessRuleError, match="missing enabled default agent for dev.code"
    ):
        CreateTaskUseCase(uow, repo, agent_config_reader=only_review_for_dev).execute(
            _create_input(
                task_id="SH-NO-DEV",
                risk_level="high",
                branch="task/sh-no-dev",
                base_sha=BASE_SHA,
                authorize=True,
            )
        )
    assert uow.committed == 0
    assert "SH-NO-DEV" not in repo.tasks

    only_dev_for_reviewer = FakeDynamicConfigReader(
        (
            _agent("agy-dev", "google", "gemini-4-neon"),
            _agent("codex-dev", "openai", "gpt-6-luna"),
        )
    )
    with pytest.raises(
        BusinessRuleError, match="no enabled routing candidate for reviewer.review"
    ):
        CreateTaskUseCase(uow, repo, agent_config_reader=only_dev_for_reviewer).execute(
            _create_input(
                task_id="SH-NO-REV",
                risk_level="high",
                branch="task/sh-no-rev",
                base_sha=BASE_SHA,
                authorize=True,
            )
        )
    assert uow.committed == 0
    assert "SH-NO-REV" not in repo.tasks
