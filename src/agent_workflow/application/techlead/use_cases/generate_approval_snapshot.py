"""Layer: Application
Responsibility: Generate a deterministic approval snapshot from an explicit Owner pin.
Dependencies: Standard library and Tech Lead application contracts.
"""

from agent_workflow.application.techlead.approval import build_snapshot
from agent_workflow.application.techlead.dtos import ApprovalSnapshot, SnapshotCommand
from agent_workflow.application.techlead.ports import ITechLeadBacklog
from agent_workflow.application.techlead.validators import (
    validate_approval,
    validate_page_id,
    validate_task_id,
)


class GenerateApprovalSnapshotUseCase:
    """Read-only: produces the LEAN-01 snapshot, never dispatches or writes."""

    def __init__(self, backlog: ITechLeadBacklog) -> None:
        self._backlog = backlog

    async def execute(self, command: SnapshotCommand) -> ApprovalSnapshot:
        page_id = validate_page_id(command.page_id)
        task_id = validate_task_id(command.task_id)
        approval = validate_approval(command.approval)
        state = await self._backlog.read_task(page_id)
        return build_snapshot(state, task_id, approval)
