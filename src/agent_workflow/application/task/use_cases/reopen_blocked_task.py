"""Layer: Application
Responsibility: Atomically acknowledge BLOCKED dispatch rows and reopen a task to DRAFT.
Dependencies: Unit of Work port, task reopen repository port/DTOs, and Domain validation rules.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.shared.unit_of_work import IUnitOfWork
from agent_workflow.application.task.backlog_dtos import (
    ReopenBlockedTaskInput as ReopenBlockedTaskInput,
)
from agent_workflow.application.task.backlog_dtos import TaskSummary
from agent_workflow.application.task.backlog_ports import ITaskReopenRepository
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import DispatchStatus, WorkflowStatus
from agent_workflow.domain.task.backlog import validate_nonblank_str

_MAX_REASON_LENGTH = 500
_TERMINAL_STATUSES = frozenset(
    (
        WorkflowStatus.APPROVED,
        WorkflowStatus.MERGED,
        WorkflowStatus.CANCELLED,
    )
)


def _sanitize_reason(reason: str) -> str:
    validated = validate_nonblank_str(reason, "reason")
    if any(ord(ch) < 32 and ch not in ("\n", "\r", "\t") for ch in validated):
        raise BusinessRuleError("reason must not contain control characters")
    if len(validated) > _MAX_REASON_LENGTH:
        raise BusinessRuleError(
            f"reason must be at most {_MAX_REASON_LENGTH} characters"
        )
    return validated.strip()


class ReopenBlockedTaskUseCase:
    """Atomically release BLOCKED dispatch slot(s) and transition a task back to DRAFT."""

    def __init__(
        self,
        uow: IUnitOfWork,
        repository: ITaskReopenRepository,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._uow = uow
        self._repository = repository
        self._clock = clock

    def execute(self, request: ReopenBlockedTaskInput) -> TaskSummary:
        if type(request) is not ReopenBlockedTaskInput:
            raise InvalidApplicationRequestError("ReopenBlockedTaskInput is required")
        task_id = validate_nonblank_str(request.task_id, "task_id")
        reason = _sanitize_reason(request.reason)

        with self._uow:
            existing = self._repository.get_for_update(task_id)
            if existing is None:
                raise BusinessRuleError("unknown task")
            if existing.status in _TERMINAL_STATUSES:
                raise BusinessRuleError(
                    f"cannot reopen task in {existing.status.value} status"
                )

            open_statuses = self._repository.lock_open_dispatch_statuses(task_id)
            if DispatchStatus.ACTIVE.value in open_statuses:
                raise BusinessRuleError("cannot reopen task with an ACTIVE dispatch")
            if not any(
                status
                in (
                    DispatchStatus.BLOCKED.value,
                    DispatchStatus.PRE_PUBLISH_BLOCKED.value,
                )
                for status in open_statuses
            ):
                if existing.status is WorkflowStatus.ESCALATED:
                    raise BusinessRuleError(
                        "cannot reopen task in ESCALATED status without a BLOCKED dispatch"
                    )
                raise BusinessRuleError("task has no BLOCKED dispatch to reopen")

            now = self._clock()
            acknowledged = self._repository.reopen_from_blocked(
                task_id=existing.task_id,
                previous_status=existing.status,
                reason=reason,
                now=now,
            )
            if acknowledged < 1:
                raise BusinessRuleError("task has no BLOCKED dispatch to reopen")

            dep_statuses = (
                self._repository.get_task_statuses(existing.depends_on)
                if existing.depends_on
                else {}
            )
            self._uow.commit()

        dependencies_met = all(
            dep_statuses.get(dep_id) == WorkflowStatus.MERGED
            for dep_id in existing.depends_on
        )
        return TaskSummary(
            task_id=existing.task_id,
            title=existing.title,
            status=WorkflowStatus.DRAFT,
            repository=existing.repository,
            branch=existing.branch,
            base_sha=existing.base_sha,
            requested_effort=existing.requested_effort,
            risk_level=existing.risk_level,
            priority=existing.priority,
            parent_task_id=existing.parent_task_id,
            depends_on=existing.depends_on,
            dependencies_met=dependencies_met,
            allowed_write_paths=existing.allowed_write_paths,
            created_at=existing.created_at,
            updated_at=now,
            phase_assignments=existing.phase_assignments,
        )
