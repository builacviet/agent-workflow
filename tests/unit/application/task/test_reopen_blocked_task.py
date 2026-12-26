"""Pure Application unit tests for ReopenBlockedTaskUseCase."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.task.backlog_dtos import (
    ReopenBlockedTaskInput,
    TaskBacklogRecord,
)
from agent_workflow.application.task.use_cases.reopen_blocked_task import (
    ReopenBlockedTaskUseCase,
)
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus


class _FakeUoW:
    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False

    def __enter__(self) -> _FakeUoW:
        return self

    def __exit__(self, exc_type, _exc, _tb) -> None:
        if exc_type is not None or not self.committed:
            self.rolled_back = True

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


class _FakeReopenRepo:
    def __init__(
        self,
        record: TaskBacklogRecord | None,
        open_statuses: tuple[str, ...] = (),
        dep_statuses: dict[str, WorkflowStatus] | None = None,
    ) -> None:
        self.record = record
        self.open_statuses = open_statuses
        self.dep_statuses = dep_statuses or {}
        self.reopened_calls: list[tuple[str, WorkflowStatus, str, float]] = []

    def get_for_update(self, task_id: str) -> TaskBacklogRecord | None:
        if self.record is not None and self.record.task_id == task_id:
            return self.record
        return None

    def lock_open_dispatch_statuses(self, task_id: str) -> tuple[str, ...]:
        return self.open_statuses

    def reopen_from_blocked(
        self,
        task_id: str,
        previous_status: WorkflowStatus,
        reason: str,
        now: float,
    ) -> int:
        self.reopened_calls.append((task_id, previous_status, reason, now))
        return sum(
            1 for s in self.open_statuses if s in ("BLOCKED", "PRE_PUBLISH_BLOCKED")
        )

    def get_task_statuses(self, task_ids: Sequence[str]) -> dict[str, WorkflowStatus]:
        return {
            tid: self.dep_statuses[tid] for tid in task_ids if tid in self.dep_statuses
        }


def _record(
    status: WorkflowStatus = WorkflowStatus.READY,
) -> TaskBacklogRecord:
    return TaskBacklogRecord(
        task_id="SH-02B-6",
        title="Watch Loop",
        description="Desc",
        acceptance_criteria=("AC-1",),
        definition_of_done="DoD",
        repository="builacviet/agent-workflow",
        branch="codex/sh-02b-6-watch-loop",
        base_sha="b75269f1b81c7652678d5647f58af61bf2ad123d",
        requested_effort="medium",
        risk_level="high",
        require_verified_effort=True,
        context_paths=("README.md",),
        allowed_write_paths=(),
        parent_task_id=None,
        depends_on=("DEP-1",),
        priority=100,
        status=status,
        created_at=10.0,
        updated_at=20.0,
    )


def test_reopen_blocked_task_commits_and_returns_draft_summary():
    uow = _FakeUoW()
    repo = _FakeReopenRepo(
        _record(WorkflowStatus.READY),
        open_statuses=("BLOCKED",),
        dep_statuses={"DEP-1": WorkflowStatus.MERGED},
    )
    uc = ReopenBlockedTaskUseCase(uow, repo, clock=lambda: 500.0)

    summary = uc.execute(
        ReopenBlockedTaskInput(task_id="SH-02B-6", reason="  retry after fix  ")
    )

    assert uow.committed is True
    assert uow.rolled_back is False
    assert summary.status == WorkflowStatus.DRAFT
    assert summary.updated_at == 500.0
    assert summary.dependencies_met is True
    assert repo.reopened_calls == [
        ("SH-02B-6", WorkflowStatus.READY, "retry after fix", 500.0)
    ]


def test_reopen_blocked_task_fails_closed_on_invalid_input_and_state():
    uow = _FakeUoW()
    repo = _FakeReopenRepo(_record(WorkflowStatus.APPROVED), open_statuses=("BLOCKED",))
    uc = ReopenBlockedTaskUseCase(uow, repo, clock=lambda: 100.0)

    with pytest.raises(InvalidApplicationRequestError):
        uc.execute("bad")  # type: ignore[arg-type]

    with pytest.raises(BusinessRuleError, match="APPROVED"):
        uc.execute(ReopenBlockedTaskInput(task_id="SH-02B-6", reason="retry"))
    assert uow.committed is False
    assert uow.rolled_back is True


def test_reopen_pre_publish_blocked_task_commits_and_returns_draft_summary():
    uow = _FakeUoW()
    repo = _FakeReopenRepo(
        _record(WorkflowStatus.CHANGES_REQUESTED),
        open_statuses=("PRE_PUBLISH_BLOCKED",),
        dep_statuses={"DEP-1": WorkflowStatus.MERGED},
    )
    uc = ReopenBlockedTaskUseCase(uow, repo, clock=lambda: 600.0)

    summary = uc.execute(
        ReopenBlockedTaskInput(task_id="SH-02B-6", reason="retry after pre-publish")
    )

    assert uow.committed is True
    assert uow.rolled_back is False
    assert summary.status == WorkflowStatus.DRAFT
    assert summary.updated_at == 600.0
    assert repo.reopened_calls == [
        (
            "SH-02B-6",
            WorkflowStatus.CHANGES_REQUESTED,
            "retry after pre-publish",
            600.0,
        )
    ]


def test_reopen_escalated_task_acknowledges_old_dispatch_and_returns_draft():
    uow = _FakeUoW()
    repo = _FakeReopenRepo(
        _record(WorkflowStatus.ESCALATED),
        open_statuses=("PRE_PUBLISH_BLOCKED",),
    )
    uc = ReopenBlockedTaskUseCase(uow, repo, clock=lambda: 700.0)

    summary = uc.execute(
        ReopenBlockedTaskInput(task_id="SH-02B-6", reason="retry after escalation")
    )

    assert uow.committed is True
    assert uow.rolled_back is False
    assert summary.status == WorkflowStatus.DRAFT
    assert repo.reopened_calls == [
        ("SH-02B-6", WorkflowStatus.ESCALATED, "retry after escalation", 700.0)
    ]


@pytest.mark.parametrize("status", (WorkflowStatus.MERGED, WorkflowStatus.CANCELLED))
def test_reopen_rejects_other_terminal_statuses(status: WorkflowStatus):
    uow = _FakeUoW()
    repo = _FakeReopenRepo(_record(status), open_statuses=("PRE_PUBLISH_BLOCKED",))
    uc = ReopenBlockedTaskUseCase(uow, repo, clock=lambda: 800.0)

    with pytest.raises(BusinessRuleError, match=status.value):
        uc.execute(ReopenBlockedTaskInput(task_id="SH-02B-6", reason="retry"))

    assert uow.committed is False
    assert uow.rolled_back is True
    assert repo.reopened_calls == []
