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
    seen: list[tuple[WorkflowStatus | None, str | None, bool, int | None]] = []

    class FakeReader:
        def list_tasks(
            self,
            *,
            status: WorkflowStatus | None = None,
            parent_task_id: str | None = None,
            include_terminal: bool = False,
            limit: int | None = None,
        ) -> tuple[TaskSummary, ...]:
            seen.append((status, parent_task_id, include_terminal, limit))
            return ()

    uc = ListTasksUseCase(FakeReader())
    assert uc.execute(ListTasksInput(status="DRAFT", parent_task_id="P-1")) == ()
    assert uc.execute(ListTasksInput(include_terminal=True, limit=5)) == ()
    assert seen == [
        (WorkflowStatus.DRAFT, "P-1", False, None),
        (None, None, True, 5),
    ]

    with pytest.raises(InvalidApplicationRequestError, match="unsupported"):
        uc.execute(ListTasksInput(status="NOT_A_STATUS"))

    for bad_limit in (0, -1, True, "5"):
        with pytest.raises(InvalidApplicationRequestError, match="positive integer"):
            uc.execute(ListTasksInput(limit=bad_limit))  # type: ignore[arg-type]

    with pytest.raises(InvalidApplicationRequestError, match="bool"):
        uc.execute(ListTasksInput(include_terminal=1))  # type: ignore[arg-type]
