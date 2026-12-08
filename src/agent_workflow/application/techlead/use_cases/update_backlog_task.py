"""Layer: Application
Responsibility: Update one backlog task under revision concurrency and optionally dispatch it.
Dependencies: Standard library and Tech Lead application contracts.
"""

from agent_workflow.application.techlead.approval import (
    PENDING_GATE,
    contract_digest,
    contract_projection,
    desired_projection,
    removable_blocks,
)
from agent_workflow.application.techlead.dtos import (
    TaskFields,
    TaskWriteResult,
    UpdateTaskCommand,
)
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.ports import ITaskGuard, ITechLeadBacklog
from agent_workflow.application.techlead.use_cases.create_backlog_task import BUSY
from agent_workflow.application.techlead.use_cases.dispatch_approved_task import (
    DispatchApprovedTaskUseCase,
)
from agent_workflow.application.techlead.validators import (
    validate_approval,
    validate_contract,
    validate_page_id,
    validate_revision,
    validate_task_fields,
    validate_task_id,
)


class UpdateBacklogTaskUseCase:
    def __init__(
        self,
        backlog: ITechLeadBacklog,
        guard: ITaskGuard,
        dispatch: DispatchApprovedTaskUseCase,
    ) -> None:
        self._backlog = backlog
        self._guard = guard
        self._dispatch = dispatch

    async def execute(self, command: UpdateTaskCommand) -> TaskWriteResult:
        page_id = validate_page_id(command.page_id)
        task_id = validate_task_id(command.task_id)
        expected = validate_revision(command.expected_revision)
        fields = validate_task_fields(command.fields)
        contract = (
            None if command.contract is None else validate_contract(command.contract)
        )
        if command.dispatch is not None:
            validate_approval(command.dispatch)
        if not self._guard.acquire(task_id):
            raise TechLeadError(BUSY)
        try:
            state = await self._backlog.read_task(page_id)
            if state.task_id != task_id:
                raise TechLeadError("Task ID does not match the backlog page")
            if state.archived:
                raise TechLeadError("Archived task cannot be updated")
            live = contract_digest(state.blocks)
            already_applied = (
                contract is not None
                and (live == expected or state.owner_gate == PENDING_GATE)
                and contract_projection(state.blocks) == desired_projection(contract)
            )
            if live != expected and not already_applied:
                raise TechLeadError(
                    f"Task contract revision conflict; current revision {live}"
                )
            rewrite = contract is not None and not already_applied
            # Any contract change revokes the prior Owner approval before the
            # content changes, so a partial failure never leaves it Approved.
            gate = PENDING_GATE if rewrite else None
            changed = rewrite or fields != TaskFields()
            if fields != TaskFields() or gate is not None:
                await self._backlog.update_properties(page_id, fields, gate)
            if rewrite:
                await self._backlog.replace_contract(
                    page_id, removable_blocks(state.blocks), contract
                )
            if changed:
                state = await self._backlog.read_task(page_id)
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
            created=False,
            changed=changed,
            duplicate=False,
            dispatch=outcome,
        )
