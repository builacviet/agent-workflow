"""Unit tests for ListTasksUseCase."""

from __future__ import annotations

import pytest

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.task.backlog_dtos import (
    ListTasksInput,
    TaskSummary,
)
from agent_workflow.application.task.use_cases.list_tasks import ListTasksUseCase
from agent_workflow.domain.states import WorkflowStatus


def test_list_tasks_passes_filters_and_validates_status():
    seen: list[tuple[WorkflowStatus | None, str | None]] = []

    class FakeReader:
        def list_tasks(
            self,
            *,
            status: WorkflowStatus | None = None,
            parent_task_id: str | None = None,
        ) -> tuple[TaskSummary, ...]:
            seen.append((status, parent_task_id))
            return ()

    uc = ListTasksUseCase(FakeReader())
    assert uc.execute(ListTasksInput(status="DRAFT", parent_task_id="P-1")) == ()
    assert seen == [(WorkflowStatus.DRAFT, "P-1")]

    with pytest.raises(InvalidApplicationRequestError, match="unsupported"):
        uc.execute(ListTasksInput(status="NOT_A_STATUS"))
