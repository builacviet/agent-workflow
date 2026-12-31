"""Unit tests for UpdateTaskUseCase."""

from __future__ import annotations

import pytest
from test_create_task import (
    BASE_SHA,
    FakeDynamicConfigReader,
    FakeUoW,
    InMemoryBacklogRepo,
    _agent,
    _create_input,
)

from agent_workflow.application.task.backlog_dtos import UpdateTaskInput
from agent_workflow.application.task.use_cases.create_task import CreateTaskUseCase
from agent_workflow.application.task.use_cases.update_task import UpdateTaskUseCase
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus


def test_update_draft_then_authorize_and_reject_post_authorization_edits():
    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    now = iter([100.0, 200.0, 300.0])
    create_uc = CreateTaskUseCase(uow, repo, clock=lambda: next(now))
    update_uc = UpdateTaskUseCase(uow, repo, clock=lambda: next(now))

    create_uc.execute(_create_input(branch=None, base_sha=None))

    updated = update_uc.execute(
        UpdateTaskInput(task_id="SH-01", title="Updated", priority=10)
    )
    assert updated.status == WorkflowStatus.DRAFT
    assert updated.title == "Updated"
    assert updated.priority == 10

    authorized = update_uc.execute(
        UpdateTaskInput(
            task_id="SH-01",
            branch="codex/sh-01",
            base_sha=BASE_SHA,
            authorize=True,
        )
    )
    assert authorized.status == WorkflowStatus.READY
    assert authorized.branch == "codex/sh-01"
    assert authorized.base_sha == BASE_SHA

    with pytest.raises(BusinessRuleError, match="only DRAFT"):
        update_uc.execute(UpdateTaskInput(task_id="SH-01", priority=5))
    with pytest.raises(BusinessRuleError, match="only DRAFT"):
        update_uc.execute(UpdateTaskInput(task_id="SH-01", authorize=True))


def test_update_authorize_snapshots_assignments_and_keeps_snapshot_after_config_change():
    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    reader = FakeDynamicConfigReader(
        (
            _agent("agy-dev", "google", "gemini-4-hydrogen"),
            _agent("codex-review", "openai", "gpt-6-luna"),
        )
    )
    CreateTaskUseCase(uow, repo).execute(_create_input())
    updated = UpdateTaskUseCase(uow, repo, agent_config_reader=reader).execute(
        UpdateTaskInput(
            task_id="SH-01", branch="codex/sh-01", base_sha=BASE_SHA, authorize=True
        )
    )
    snapshot = dict(updated.phase_assignments)
    reader.agents.clear()

    assert snapshot["dev.code"].agent == "agy-dev"
    assert snapshot["reviewer.review"].agent == "codex-review"
    assert repo.tasks["SH-01"].phase_assignments == snapshot


def test_update_returns_write_path_suggestions_and_protected_warning(
    tmp_path, monkeypatch
):
    source = tmp_path / "src/pkg"
    source.mkdir(parents=True)
    (source / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source / "consumer.py").write_text(
        "from pkg.core import VALUE\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    CreateTaskUseCase(uow, repo).execute(
        _create_input(context_paths=(), allowed_write_paths=("src/pkg/core.py",))
    )

    result = UpdateTaskUseCase(uow, repo).execute(
        UpdateTaskInput(
            task_id="SH-01",
            allowed_write_paths=("docs/architecture.md",),
            allow_protected_paths=True,
        )
    )

    assert "src/pkg/consumer.py" in result.suggested_missing_paths
    assert "docs/architecture.md" in result.protected_paths_warning


def test_update_task_rejects_protected_paths_without_allow_protected_paths():
    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    CreateTaskUseCase(uow, repo).execute(_create_input())
    committed_before = uow.committed

    with pytest.raises(BusinessRuleError, match=r"pyproject\.toml"):
        UpdateTaskUseCase(uow, repo).execute(
            UpdateTaskInput(
                task_id="SH-01",
                allowed_write_paths=("pyproject.toml",),
                allow_protected_paths=False,
            )
        )

    assert uow.committed == committed_before
    assert repo.tasks["SH-01"].allowed_write_paths == (
        "src/agent_workflow/domain/states.py",
    )


def test_update_task_rejects_parent_and_dependency_cycles():
    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 100.0)
    update_uc = UpdateTaskUseCase(uow, repo, clock=lambda: 200.0)

    create_uc.execute(_create_input(task_id="T-1"))
    create_uc.execute(
        _create_input(task_id="T-2", parent_task_id="T-1", depends_on=("T-1",))
    )

    with pytest.raises(BusinessRuleError, match="cycle"):
        update_uc.execute(UpdateTaskInput(task_id="T-1", parent_task_id="T-2"))

    with pytest.raises(BusinessRuleError, match="cycle"):
        update_uc.execute(UpdateTaskInput(task_id="T-1", depends_on=("T-2",)))


def test_update_with_unmerged_dependencies_rejects_non_null_base_sha():
    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    create_uc = CreateTaskUseCase(uow, repo)
    create_uc.execute(_create_input(task_id="P-1"))
    create_uc.execute(_create_input(task_id="C-1", depends_on=("P-1",)))

    with pytest.raises(
        BusinessRuleError,
        match="base_sha must be null while dependencies are not merged",
    ):
        UpdateTaskUseCase(uow, repo).execute(
            UpdateTaskInput(task_id="C-1", base_sha=BASE_SHA)
        )

    assert repo.tasks["C-1"].base_sha is None


def test_update_task_authorizes_into_queued_and_locks_further_edits():
    from dataclasses import replace

    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    now = iter([100.0, 200.0, 300.0, 400.0, 500.0, 600.0])
    create_uc = CreateTaskUseCase(uow, repo, clock=lambda: next(now))
    update_uc = UpdateTaskUseCase(uow, repo, clock=lambda: next(now))

    create_uc.execute(
        _create_input(
            task_id="P-1", branch="codex/p1", base_sha=BASE_SHA, authorize=True
        )
    )
    create_uc.execute(
        _create_input(task_id="C-1", branch=None, base_sha=None, depends_on=("P-1",))
    )

    with pytest.raises(BusinessRuleError, match="branch is required"):
        update_uc.execute(UpdateTaskInput(task_id="C-1", authorize=True))

    queued = update_uc.execute(
        UpdateTaskInput(
            task_id="C-1",
            branch="codex/c1",
            base_sha=None,
            authorize=True,
        )
    )
    assert queued.status == WorkflowStatus.QUEUED
    assert queued.branch == "codex/c1"
    assert queued.base_sha is None
    assert queued.dependencies_met is False
    assert repo.events[-1] == ("C-1", "DRAFT", "QUEUED", "TASK_QUEUED")

    # QUEUED tasks are locked against update_task edits just like READY.
    with pytest.raises(BusinessRuleError, match="only DRAFT"):
        update_uc.execute(UpdateTaskInput(task_id="C-1", priority=5))
    with pytest.raises(BusinessRuleError, match="only DRAFT"):
        update_uc.execute(
            UpdateTaskInput(task_id="C-1", base_sha=BASE_SHA, authorize=True)
        )

    # A valid explicit base SHA retains immediate authorization when deps are merged.
    create_uc.execute(
        _create_input(
            task_id="C-2", branch="codex/c2", base_sha=None, depends_on=("P-1",)
        )
    )
    repo.tasks["P-1"] = replace(repo.tasks["P-1"], status=WorkflowStatus.MERGED)

    ready = update_uc.execute(
        UpdateTaskInput(task_id="C-2", base_sha=BASE_SHA, authorize=True)
    )
    assert ready.status == WorkflowStatus.READY
    assert ready.base_sha == BASE_SHA
    assert ready.dependencies_met is True
    assert repo.events[-1] == ("C-2", "DRAFT", "READY", "TASK_AUTHORIZED")

    create_uc.execute(_create_input(task_id="C-3", branch=None, base_sha=None))
    with pytest.raises(BusinessRuleError, match="does not exist"):
        update_uc.execute(
            UpdateTaskInput(task_id="C-3", depends_on=("MISSING",), authorize=True)
        )


@pytest.mark.parametrize("merged_dependency", [False, True])
def test_update_authorizes_without_base_sha_into_queued(merged_dependency):
    from dataclasses import replace

    repo = InMemoryBacklogRepo()
    uow = FakeUoW()
    create = CreateTaskUseCase(uow, repo)
    create.execute(_create_input(task_id="P"))
    repo.tasks["P"] = replace(repo.tasks["P"], status=WorkflowStatus.MERGED)
    create.execute(
        _create_input(task_id="C", depends_on=("P",) if merged_dependency else ())
    )
    result = UpdateTaskUseCase(uow, repo).execute(
        UpdateTaskInput(task_id="C", branch="codex/c", authorize=True)
    )
    assert result.status == WorkflowStatus.READY
    assert result.base_sha is None
    assert result.dependencies_met is True
    assert repo.events[-1][-1] == "TASK_AUTHORIZED"


def test_update_rejects_model_disabled_in_runtime_catalog_before_mutation():
    from dataclasses import replace

    from agent_workflow.domain.runtime.dynamic_config import RuntimeModelConfig
    from agent_workflow.domain.task.backlog import PhaseAssignment

    model = "gpt-6.3-astra"
    reader = FakeDynamicConfigReader(
        (replace(_agent("codex-dev", "openai", model), allowed_models=()),)
    )
    reader.runtime_models = (
        RuntimeModelConfig("codex", model, "openai", "openai", ("medium",)),
    )
    uow, repo = FakeUoW(), InMemoryBacklogRepo()
    assignment = {"dev.code": PhaseAssignment("codex-dev", "openai", model, "medium")}
    CreateTaskUseCase(uow, repo, agent_config_reader=reader).execute(
        _create_input(phase_assignments=assignment)
    )
    reader.runtime_models = (replace(reader.runtime_models[0], enabled=False),)
    commits = uow.committed
    before = repo.tasks["SH-01"]
    with pytest.raises(BusinessRuleError, match="allowed_models"):
        UpdateTaskUseCase(uow, repo, agent_config_reader=reader).execute(
            UpdateTaskInput(task_id="SH-01", phase_assignments=assignment)
        )
    assert uow.committed == commits
    assert repo.tasks["SH-01"] == before
