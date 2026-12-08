"""Unit tests for CreateTaskUseCase."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from agent_workflow.application.task.backlog_dtos import (
    CreateTaskInput,
    TaskBacklogRecord,
)
from agent_workflow.application.task.use_cases.create_task import CreateTaskUseCase
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus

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


def test_create_task_authorize_immediately_validates_contract():
    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 100.0)

    with pytest.raises(BusinessRuleError, match="branch and base_sha"):
        create_uc.execute(_create_input(authorize=True))

    created = create_uc.execute(
        _create_input(branch="codex/sh-01", base_sha=BASE_SHA, authorize=True)
    )
    assert created.status == WorkflowStatus.AWAITING_HANDOFF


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
