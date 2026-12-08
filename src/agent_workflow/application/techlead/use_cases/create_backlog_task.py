"""Layer: Application
Responsibility: Create one backlog task idempotently and optionally dispatch it.
Dependencies: Standard library and Tech Lead application contracts.
"""

from dataclasses import replace

from agent_workflow.application.techlead.approval import (
    PENDING_GATE,
    contract_digest,
    contract_projection,
    desired_projection,
)
from agent_workflow.application.techlead.dtos import (
    CreateTaskCommand,
    TaskWriteResult,
)
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.ports import ITaskGuard, ITechLeadBacklog
from agent_workflow.application.techlead.use_cases.dispatch_approved_task import (
    DispatchApprovedTaskUseCase,
)
from agent_workflow.application.techlead.validators import (
    validate_approval,
    validate_contract,
    validate_task_fields,
    validate_task_id,
)

BUSY = "Another write for this task is in progress; retry later"


class CreateBacklogTaskUseCase:
    def __init__(
        self,
        backlog: ITechLeadBacklog,
        guard: ITaskGuard,
        dispatch: DispatchApprovedTaskUseCase,
    ) -> None:
        self._backlog = backlog
        self._guard = guard
        self._dispatch = dispatch

    async def execute(self, command: CreateTaskCommand) -> TaskWriteResult:
        task_id = validate_task_id(command.task_id)
        fields = validate_task_fields(command.fields)
        if fields.title is None:
            raise TechLeadError("Task title is required")
        contract = validate_contract(command.contract)
        if command.dispatch is not None:
            validate_approval(command.dispatch)
        if fields.status is None:
            fields = replace(fields, status="Backlog")
        if not self._guard.acquire(task_id):
            raise TechLeadError(BUSY)
        try:
            # Task ID is the idempotency key: a retry after an unverified create
            # finds the existing page instead of creating a duplicate.
            existing = await self._backlog.find_tasks(task_id)
            if len(existing) > 1:
                raise TechLeadError("Duplicate backlog tasks exist; reconcile first")
            duplicate = bool(existing)
            if duplicate:
                page_id = existing[0].page_id
            else:
                created = await self._backlog.create_task(
                    task_id, fields, PENDING_GATE, contract
                )
                page_id = created.page_id
            state = await self._backlog.read_task(page_id)
            if state.task_id != task_id:
                raise TechLeadError("Task ID does not match the backlog page")
            if duplicate:
                if state.archived:
                    raise TechLeadError(
                        "Existing backlog task is archived; reconcile first"
                    )
                if contract_projection(state.blocks) != desired_projection(contract):
                    raise TechLeadError(
                        "Task ID already exists with a different contract"
                    )
            outcome = None
            if command.dispatch is not None:
                outcome = await self._dispatch.execute(state, task_id, command.dispatch)
        finally:
            self._guard.release(task_id)
        return TaskWriteResult(
            task_id=task_id,
            page_id=state.page_id,
            url=state.url,
            status=state.status,
            owner_gate=state.owner_gate,
            revision=contract_digest(state.blocks),
            created=not duplicate,
            changed=not duplicate,
            duplicate=duplicate,
            dispatch=outcome,
        )
