"""Layer: Application
Responsibility: Query ordered task backlog summaries with optional status and parent filters.
Dependencies: Application task backlog reader port/DTOs and Domain workflow states.
"""

from __future__ import annotations

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.task.backlog_dtos import (
    ListTasksInput,
    TaskSummary,
)
from agent_workflow.application.task.backlog_ports import ITaskBacklogReader
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.backlog import validate_nonblank_str


class ListTasksUseCase:
    def __init__(self, reader: ITaskBacklogReader) -> None:
        self._reader = reader

    def execute(self, request: ListTasksInput | None = None) -> tuple[TaskSummary, ...]:
        query = ListTasksInput() if request is None else request
        if type(query) is not ListTasksInput:
            raise InvalidApplicationRequestError("ListTasksInput is required")

        status: WorkflowStatus | None = None
        if query.status is not None:
            if isinstance(query.status, WorkflowStatus):
                status = query.status
            elif type(query.status) is str:
                try:
                    status = WorkflowStatus(query.status)
                except ValueError:
                    raise InvalidApplicationRequestError(
                        f"unsupported workflow status: {query.status}"
                    ) from None
            else:
                raise InvalidApplicationRequestError("status must be a string")

        parent_task_id: str | None = None
        if query.parent_task_id is not None:
            parent_task_id = validate_nonblank_str(
                query.parent_task_id, "parent_task_id"
            )

        if type(query.include_terminal) is not bool:
            raise InvalidApplicationRequestError("include_terminal must be a bool")

        if query.limit is not None and (
            type(query.limit) is not int or query.limit <= 0
        ):
            raise InvalidApplicationRequestError("limit must be a positive integer")

        return self._reader.list_tasks(
            status=status,
            parent_task_id=parent_task_id,
            include_terminal=query.include_terminal,
            limit=query.limit,
        )
