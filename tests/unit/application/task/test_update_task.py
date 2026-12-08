"""Unit tests for UpdateTaskUseCase."""

from __future__ import annotations

import pytest
from test_create_task import BASE_SHA, FakeUoW, InMemoryBacklogRepo, _create_input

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
    assert authorized.status == WorkflowStatus.AWAITING_HANDOFF
    assert authorized.branch == "codex/sh-01"
    assert authorized.base_sha == BASE_SHA

    with pytest.raises(BusinessRuleError, match="only DRAFT"):
        update_uc.execute(UpdateTaskInput(task_id="SH-01", priority=5))
    with pytest.raises(BusinessRuleError, match="only DRAFT"):
        update_uc.execute(UpdateTaskInput(task_id="SH-01", authorize=True))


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
