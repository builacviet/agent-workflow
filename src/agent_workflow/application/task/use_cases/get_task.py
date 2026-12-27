"""Layer: Application
Responsibility: Fetch complete task details (SQL columns, metadata, and dependencies) for any status.
Dependencies: Application task backlog reader port/DTOs and Domain validation.
"""

from __future__ import annotations

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.task.backlog_dtos import TaskDetails
from agent_workflow.application.task.backlog_ports import ITaskBacklogReader
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.task.backlog import validate_nonblank_str


class GetTaskUseCase:
    def __init__(self, reader: ITaskBacklogReader) -> None:
        self._reader = reader

    def execute(self, task_id: str) -> TaskDetails:
        try:
            clean_id = validate_nonblank_str(task_id, "task_id")
        except BusinessRuleError as exc:
            raise InvalidApplicationRequestError(str(exc)) from None
        details = self._reader.get_task(clean_id)
        if details is None:
            raise InvalidApplicationRequestError(f"task not found: {clean_id}")
        return details
