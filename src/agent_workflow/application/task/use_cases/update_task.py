"""Layer: Application
Responsibility: Update mutable backlog fields on DRAFT tasks and optionally authorize to READY or QUEUED.
Dependencies: Unit of Work port, task backlog port/DTOs, and Domain task backlog rules.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.runtime.dynamic_config_ports import (
    IDynamicConfigReader,
)
from agent_workflow.application.shared.unit_of_work import IUnitOfWork
from agent_workflow.application.task.backlog_dtos import (
    UNSET,
    TaskBacklogRecord,
    TaskSummary,
    UpdateTaskInput,
)
from agent_workflow.application.task.backlog_ports import ITaskBacklogRepository
from agent_workflow.application.task.use_cases.create_task import (
    resolve_authorized_status,
    snapshot_authorized_phase_assignments,
    validate_task_phase_assignments_against_db,
)
from agent_workflow.application.task.write_path_suggester import (
    auto_merge_non_protected_tests,
)
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.protected_paths import find_protected_paths
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.backlog import (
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


class UpdateTaskUseCase:
    def __init__(
        self,
        uow: IUnitOfWork,
        repository: ITaskBacklogRepository,
        *,
        clock: Callable[[], float] = time.time,
        agent_config_reader: IDynamicConfigReader | None = None,
    ) -> None:
        self._uow = uow
        self._repository = repository
        self._clock = clock
        self._agent_config_reader = agent_config_reader

    def execute(self, request: UpdateTaskInput) -> TaskSummary:
        if type(request) is not UpdateTaskInput:
            raise InvalidApplicationRequestError("UpdateTaskInput is required")
        if type(request.authorize) is not bool:
            raise BusinessRuleError("authorize must be a boolean")
        if type(request.allow_protected_paths) is not bool:
            raise BusinessRuleError("allow_protected_paths must be a boolean")
        task_id = validate_nonblank_str(request.task_id, "task_id")

        if request.allowed_write_paths not in (UNSET, None):
            checked_allowed = validate_repo_relative_paths(
                request.allowed_write_paths, "allowed_write_paths"
            )
            violating_protected = find_protected_paths(checked_allowed)
            if violating_protected and not request.allow_protected_paths:
                raise BusinessRuleError(
                    "allowed_write_paths contains protected paths without allow_protected_paths=True: "
                    + ", ".join(violating_protected)
                )

        precomputed_allowed: tuple[str, ...] | None = None
        precomputed_merge: (
            tuple[
                tuple[str, ...],
                tuple[str, ...],
                tuple[str, ...],
                tuple[str, ...],
                tuple[str, ...],
            ]
            | None
        ) = None
        if (
            request.allowed_write_paths is not UNSET
            and request.context_paths is not UNSET
        ):
            pre_allowed = (
                ()
                if request.allowed_write_paths is None
                else validate_repo_relative_paths(
                    request.allowed_write_paths, "allowed_write_paths"
                )
            )
            pre_context = validate_repo_relative_paths(
                request.context_paths, "context_paths"
            )
            precomputed_merge = auto_merge_non_protected_tests(
                Path.cwd(), pre_allowed, pre_context
            )
            precomputed_allowed = precomputed_merge[0]

        with self._uow:
            self._repository.acquire_backlog_lock()
            existing = self._repository.get_for_update(task_id)
            if existing is None:
                raise BusinessRuleError("unknown task")
            if existing.status != WorkflowStatus.DRAFT:
                raise BusinessRuleError("only DRAFT tasks can be updated")

            title = (
                existing.title
                if request.title is UNSET
                else validate_nonblank_str(request.title, "title")
            )
            description = (
                existing.description
                if request.description is UNSET
                else validate_nonblank_str(request.description, "description")
            )
            if request.acceptance_criteria is UNSET:
                acceptance_criteria = existing.acceptance_criteria
            else:
                if type(request.acceptance_criteria) not in (list, tuple):
                    raise BusinessRuleError(
                        "acceptance_criteria must be a list of strings"
                    )
                acceptance_criteria = tuple(
                    validate_storage_text(item, "acceptance_criteria")
                    for item in request.acceptance_criteria
                )
            definition_of_done = (
                existing.definition_of_done
                if request.definition_of_done is UNSET
                else validate_storage_text(
                    request.definition_of_done, "definition_of_done"
                )
            )
            requested_effort = (
                existing.requested_effort
                if request.requested_effort is UNSET
                else request.requested_effort
            )
            validate_repository_and_effort(existing.repository, requested_effort)
            risk_level = (
                existing.risk_level
                if request.risk_level is UNSET
                else validate_nonblank_str(request.risk_level, "risk_level")
            )
            context_paths = (
                existing.context_paths
                if request.context_paths is UNSET
                else validate_repo_relative_paths(
                    request.context_paths, "context_paths"
                )
            )
            if request.allowed_write_paths is UNSET:
                allowed_write_paths = existing.allowed_write_paths
            elif request.allowed_write_paths is None:
                allowed_write_paths = ()
            else:
                allowed_write_paths = validate_repo_relative_paths(
                    request.allowed_write_paths, "allowed_write_paths"
                )
            parent_task_id = (
                existing.parent_task_id
                if request.parent_task_id is UNSET
                else validate_parent_task_id(task_id, request.parent_task_id)
            )
            depends_on = (
                existing.depends_on
                if request.depends_on is UNSET
                else validate_depends_on(task_id, request.depends_on)
            )
            priority = (
                existing.priority
                if request.priority is UNSET
                else validate_priority(request.priority)
            )
            branch = (
                existing.branch
                if request.branch is UNSET
                else validate_branch(request.branch)
            )
            base_sha = (
                existing.base_sha
                if request.base_sha is UNSET
                else validate_optional_base_sha(request.base_sha)
            )
            if request.phase_assignments is UNSET:
                phase_assignments = existing.phase_assignments
            else:
                phase_assignments = validate_phase_assignments(
                    request.phase_assignments
                )
            if request.phase_assignments is not UNSET or request.authorize:
                validate_task_phase_assignments_against_db(
                    phase_assignments, self._agent_config_reader
                )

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
                parent_links = self._repository.list_parent_links()
                parent_links[task_id] = parent_task_id
                validate_no_parent_cycle(task_id, parent_task_id, parent_links)
            if depends_on:
                dep_edges = self._repository.list_dependency_edges()
                dep_edges[task_id] = depends_on
                validate_no_dependency_cycle(task_id, depends_on, dep_edges)

            dep_statuses = (
                self._repository.get_task_statuses(depends_on) if depends_on else {}
            )
            dependencies_met = all(
                dep_statuses.get(dep_id) == WorkflowStatus.MERGED
                for dep_id in depends_on
            )
            if depends_on and not dependencies_met and base_sha is not None:
                raise BusinessRuleError(
                    "base_sha must be null while dependencies are not merged"
                )
            if request.authorize:
                next_status, event_action = resolve_authorized_status(
                    task_id=task_id,
                    title=title,
                    description=description,
                    acceptance_criteria=acceptance_criteria,
                    definition_of_done=definition_of_done,
                    repository=existing.repository,
                    branch=branch,
                    base_sha=base_sha,
                    requested_effort=requested_effort,
                    risk_level=risk_level,
                    require_verified_effort=existing.require_verified_effort,
                    context_paths=context_paths,
                    dependencies_met=dependencies_met,
                )
            else:
                next_status = WorkflowStatus.DRAFT
                event_action = "TASK_UPDATED"

            if precomputed_merge is not None and precomputed_allowed is not None:
                (
                    allowed_write_paths,
                    auto_added_test_paths,
                    missing_source_paths,
                    missing_test_paths,
                    protected_paths,
                ) = precomputed_merge
            else:
                (
                    allowed_write_paths,
                    auto_added_test_paths,
                    missing_source_paths,
                    missing_test_paths,
                    protected_paths,
                ) = auto_merge_non_protected_tests(
                    Path.cwd(),
                    allowed_write_paths,
                    context_paths,
                    reference_paths=existing.allowed_write_paths,
                )

            if request.authorize:
                phase_assignments = snapshot_authorized_phase_assignments(
                    dict(phase_assignments),
                    self._agent_config_reader,
                    risk_level=risk_level,
                    allowed_write_paths=allowed_write_paths,
                    rotation_key=task_id,
                )

            now = self._clock()
            updated = TaskBacklogRecord(
                task_id=existing.task_id,
                title=title,
                description=description,
                acceptance_criteria=acceptance_criteria,
                definition_of_done=definition_of_done,
                repository=existing.repository,
                branch=branch,
                base_sha=base_sha,
                requested_effort=requested_effort,
                risk_level=risk_level,
                require_verified_effort=existing.require_verified_effort,
                context_paths=context_paths,
                allowed_write_paths=allowed_write_paths,
                parent_task_id=parent_task_id,
                depends_on=depends_on,
                priority=priority,
                status=next_status,
                created_at=existing.created_at,
                updated_at=now,
                synthetic=existing.synthetic,
                phase_assignments=phase_assignments,
            )
            self._repository.update(updated, existing.status, event_action, now)
            self._uow.commit()

        return TaskSummary(
            task_id=updated.task_id,
            title=updated.title,
            status=updated.status,
            repository=updated.repository,
            branch=updated.branch,
            base_sha=updated.base_sha,
            requested_effort=updated.requested_effort,
            risk_level=updated.risk_level,
            priority=updated.priority,
            parent_task_id=updated.parent_task_id,
            depends_on=updated.depends_on,
            dependencies_met=dependencies_met,
            allowed_write_paths=updated.allowed_write_paths,
            created_at=updated.created_at,
            updated_at=updated.updated_at,
            phase_assignments=updated.phase_assignments,
            suggested_missing_paths=tuple((*missing_source_paths, *missing_test_paths)),
            suggested_missing_source_paths=missing_source_paths,
            suggested_missing_test_paths=missing_test_paths,
            auto_added_test_paths=auto_added_test_paths,
            protected_paths_warning=protected_paths,
        )
