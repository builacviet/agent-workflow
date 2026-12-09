"""Layer: Application
Responsibility: Create a DRAFT or immediately authorized task in the backlog transactionally.
Dependencies: Unit of Work port, task backlog port/DTOs, and Domain task backlog rules.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.shared.unit_of_work import IUnitOfWork
from agent_workflow.application.task.backlog_dtos import (
    CreateTaskInput,
    TaskBacklogRecord,
    TaskSummary,
)
from agent_workflow.application.task.backlog_ports import ITaskBacklogRepository
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.backlog import (
    validate_authorization_contract,
    validate_branch,
    validate_depends_on,
    validate_no_dependency_cycle,
    validate_no_parent_cycle,
    validate_nonblank_str,
    validate_optional_base_sha,
    validate_parent_task_id,
    validate_phase_assignments,
    validate_priority,
    validate_repo_relative_paths,
    validate_repository_and_effort,
    validate_storage_text,
)


def _validate_acceptance_criteria(criteria: tuple[str, ...]) -> tuple[str, ...]:
    if type(criteria) not in (list, tuple):
        raise BusinessRuleError("acceptance_criteria must be a list of strings")
    return tuple(
        validate_storage_text(item, "acceptance_criteria") for item in criteria
    )


class CreateTaskUseCase:
    def __init__(
        self,
        uow: IUnitOfWork,
        repository: ITaskBacklogRepository,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._uow = uow
        self._repository = repository
        self._clock = clock

    def execute(self, request: CreateTaskInput) -> TaskSummary:
        if type(request) is not CreateTaskInput:
            raise InvalidApplicationRequestError("CreateTaskInput is required")
        if type(request.require_verified_effort) is not bool:
            raise BusinessRuleError("require_verified_effort must be a boolean")
        if type(request.authorize) is not bool:
            raise BusinessRuleError("authorize must be a boolean")

        task_id = validate_nonblank_str(request.task_id, "task_id")
        title = validate_nonblank_str(request.title, "title")
        description = validate_nonblank_str(request.description, "description")
        definition_of_done = validate_storage_text(
            request.definition_of_done, "definition_of_done"
        )
        risk_level = validate_nonblank_str(request.risk_level, "risk_level")
        validate_repository_and_effort(request.repository, request.requested_effort)
        acceptance_criteria = _validate_acceptance_criteria(request.acceptance_criteria)
        context_paths = validate_repo_relative_paths(
            request.context_paths, "context_paths"
        )
        allowed_write_paths = (
            validate_repo_relative_paths(
                request.allowed_write_paths, "allowed_write_paths"
            )
            if request.allowed_write_paths is not None
            else ()
        )
        parent_task_id = validate_parent_task_id(task_id, request.parent_task_id)
        depends_on = validate_depends_on(task_id, request.depends_on)
        priority = validate_priority(request.priority)
        branch = validate_branch(request.branch)
        base_sha = validate_optional_base_sha(request.base_sha)
        phase_assignments = validate_phase_assignments(request.phase_assignments)

        if request.authorize:
            validate_authorization_contract(
                task_id=task_id,
                title=title,
                description=description,
                acceptance_criteria=acceptance_criteria,
                definition_of_done=definition_of_done,
                repository=request.repository,
                branch=branch,
                base_sha=base_sha,
                requested_effort=request.requested_effort,
                risk_level=risk_level,
                require_verified_effort=request.require_verified_effort,
                context_paths=context_paths,
            )
            status = WorkflowStatus.AWAITING_HANDOFF
            event_action = "TASK_AUTHORIZED"
        else:
            status = WorkflowStatus.DRAFT
            event_action = "TASK_CREATED"

        with self._uow:
            self._repository.acquire_backlog_lock()
            if self._repository.exists(task_id):
                raise BusinessRuleError("task already exists")

            referenced_ids: list[str] = []
            if parent_task_id is not None:
                referenced_ids.append(parent_task_id)
            referenced_ids.extend(depends_on)
            if referenced_ids:
                existing_ids = self._repository.existing_task_ids(referenced_ids)
                if parent_task_id is not None and parent_task_id not in existing_ids:
                    raise BusinessRuleError(
                        f"parent_task_id does not exist: {parent_task_id}"
                    )
                missing_deps = [dep for dep in depends_on if dep not in existing_ids]
                if missing_deps:
                    raise BusinessRuleError(
                        f"depends_on task does not exist: {', '.join(missing_deps)}"
                    )

            if parent_task_id is not None:
                validate_no_parent_cycle(
                    task_id, parent_task_id, self._repository.list_parent_links()
                )
            if depends_on:
                validate_no_dependency_cycle(
                    task_id, depends_on, self._repository.list_dependency_edges()
                )

            now = self._clock()
            record = TaskBacklogRecord(
                task_id=task_id,
                title=title,
                description=description,
                acceptance_criteria=acceptance_criteria,
                definition_of_done=definition_of_done,
                repository=request.repository,
                branch=branch,
                base_sha=base_sha,
                requested_effort=request.requested_effort,
                risk_level=risk_level,
                require_verified_effort=request.require_verified_effort,
                context_paths=context_paths,
                allowed_write_paths=allowed_write_paths,
                parent_task_id=parent_task_id,
                depends_on=depends_on,
                priority=priority,
                status=status,
                created_at=now,
                updated_at=now,
                phase_assignments=phase_assignments,
            )
            self._repository.create(record, event_action, now)
            dep_statuses = (
                self._repository.get_task_statuses(depends_on) if depends_on else {}
            )
            self._uow.commit()

        dependencies_met = all(
            dep_statuses.get(dep_id) == WorkflowStatus.APPROVED for dep_id in depends_on
        )
        return TaskSummary(
            task_id=record.task_id,
            title=record.title,
            status=record.status,
            repository=record.repository,
            branch=record.branch,
            base_sha=record.base_sha,
            requested_effort=record.requested_effort,
            risk_level=record.risk_level,
            priority=record.priority,
            parent_task_id=record.parent_task_id,
            depends_on=record.depends_on,
            dependencies_met=dependencies_met,
            allowed_write_paths=record.allowed_write_paths,
            created_at=record.created_at,
            updated_at=record.updated_at,
            phase_assignments=record.phase_assignments,
        )
