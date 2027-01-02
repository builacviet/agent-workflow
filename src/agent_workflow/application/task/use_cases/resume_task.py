"""Layer: Application
Responsibility: Resume an existing task in code, publish, or review mode.
Dependencies: Task resume repository, Unit of Work, and Domain validators.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.shared.unit_of_work import IUnitOfWork
from agent_workflow.application.task.backlog_dtos import ResumeTaskInput, TaskSummary
from agent_workflow.application.task.backlog_ports import ITaskResumeRepository
from agent_workflow.contracts.error_codes import WorkflowErrorCode
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.protected_paths import find_protected_paths
from agent_workflow.domain.states import DispatchStatus, WorkflowStatus
from agent_workflow.domain.task.backlog import (
    validate_nonblank_str,
    validate_phase_assignments,
    validate_repo_relative_paths,
)

_MODES = frozenset(("resume_code", "retry_publish", "extra_review_round"))


class ResumeTaskUseCase:
    def __init__(
        self,
        uow: IUnitOfWork,
        repository: ITaskResumeRepository,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._uow = uow
        self._repository = repository
        self._clock = clock

    def execute(self, request: ResumeTaskInput) -> TaskSummary:
        if type(request) is not ResumeTaskInput:
            raise InvalidApplicationRequestError("ResumeTaskInput is required")
        task_id = validate_nonblank_str(request.task_id, "task_id")
        reason = validate_nonblank_str(request.reason, "reason").strip()
        if len(reason) > 500:
            raise BusinessRuleError("reason must be at most 500 characters")
        if type(request.resume_mode) is not str or request.resume_mode not in _MODES:
            raise BusinessRuleError("unsupported resume_mode")
        if type(request.owner_confirmed_protected_paths) is not bool:
            raise BusinessRuleError("owner confirmation must be a boolean")
        if type(request.owner_confirmed_extra_review) is not bool:
            raise BusinessRuleError("extra review confirmation must be a boolean")
        if (
            request.resume_mode == "extra_review_round"
            and not request.owner_confirmed_extra_review
        ):
            raise BusinessRuleError(
                "extra_review_round requires explicit Owner confirmation"
            )
        added_paths = validate_repo_relative_paths(
            request.add_allowed_write_paths, "add_allowed_write_paths"
        )
        protected = find_protected_paths(added_paths)
        if protected and not request.owner_confirmed_protected_paths:
            raise BusinessRuleError(
                "protected paths require explicit Owner confirmation: "
                + ", ".join(protected)
            )
        phase_assignments = (
            None
            if request.phase_assignments is None
            else validate_phase_assignments(request.phase_assignments)
        )

        with self._uow:
            existing = self._repository.get_for_update(task_id)
            if existing is None:
                raise BusinessRuleError("unknown task")
            if existing.status in (
                WorkflowStatus.APPROVED,
                WorkflowStatus.MERGED,
                WorkflowStatus.CANCELLED,
            ):
                raise BusinessRuleError("cannot resume a terminal task")
            open_statuses = self._repository.lock_open_dispatch_statuses(task_id)
            if DispatchStatus.ACTIVE.value in open_statuses:
                raise BusinessRuleError("cannot resume task with an ACTIVE dispatch")

            if (
                request.resume_mode in ("resume_code", "retry_publish")
                and self._repository.latest_dispatch_error_code(task_id)
                == WorkflowErrorCode.HANDOFF_ONLY_OUTPUT.value
            ):
                raise BusinessRuleError(
                    "cannot resume a HANDOFF_ONLY_OUTPUT task; use "
                    "reopen_blocked_task to amend scope/contract in DRAFT"
                )

            if (
                request.resume_mode == "resume_code"
                and existing.current_head_sha is None
            ):
                raise BusinessRuleError(
                    "resume_code requires a prior published commit; use "
                    "reopen_blocked_task to return the task to a clean DRAFT"
                )

            now = self._clock()
            next_status = {
                "resume_code": WorkflowStatus.DRAFT,
                "retry_publish": WorkflowStatus.READY,
                "extra_review_round": WorkflowStatus.CHANGES_REQUESTED,
            }[request.resume_mode]
            completed_rounds = None
            if request.resume_mode == "extra_review_round":
                if existing.status not in (
                    WorkflowStatus.ESCALATED,
                    WorkflowStatus.CHANGES_REQUESTED,
                ):
                    raise BusinessRuleError(
                        "extra_review_round requires an escalated or changes-requested task"
                    )
                completed_rounds = max(0, 1)
            elif request.resume_mode == "retry_publish":
                if existing.status not in (
                    WorkflowStatus.BLOCKED,
                    WorkflowStatus.ESCALATED,
                    WorkflowStatus.IN_PROGRESS,
                ):
                    raise BusinessRuleError("retry_publish requires a blocked task")
            elif existing.status not in (
                WorkflowStatus.BLOCKED,
                WorkflowStatus.ESCALATED,
                WorkflowStatus.CHANGES_REQUESTED,
                WorkflowStatus.IN_PROGRESS,
            ):
                raise BusinessRuleError("resume_code requires a resumable task")

            allowed_paths = tuple(
                dict.fromkeys((*existing.allowed_write_paths, *added_paths))
            )
            newly_added_paths = tuple(
                path for path in added_paths if path not in existing.allowed_write_paths
            )
            assignments = (
                existing.phase_assignments
                if phase_assignments is None
                else phase_assignments
            )
            record = replace(
                existing,
                allowed_write_paths=allowed_paths,
                phase_assignments=assignments,
                description=(
                    existing.description
                    if request.resume_mode == "retry_publish"
                    else f"{existing.description}\n\nResume instruction: {reason}"
                ),
            )
            self._repository.resume_task(
                record=record,
                previous_status=existing.status,
                next_status=next_status,
                resume_mode=request.resume_mode,
                reason=reason,
                now=now,
                added_allowed_write_paths=newly_added_paths,
                completed_review_rounds=completed_rounds,
            )
            statuses = (
                self._repository.get_task_statuses(existing.depends_on)
                if existing.depends_on
                else {}
            )
            self._uow.commit()

        return TaskSummary(
            task_id=record.task_id,
            title=record.title,
            status=next_status,
            repository=record.repository,
            branch=record.branch,
            base_sha=record.base_sha,
            requested_effort=record.requested_effort,
            risk_level=record.risk_level,
            priority=record.priority,
            parent_task_id=record.parent_task_id,
            depends_on=record.depends_on,
            dependencies_met=all(
                statuses.get(dep_id) == WorkflowStatus.MERGED
                for dep_id in record.depends_on
            ),
            allowed_write_paths=record.allowed_write_paths,
            created_at=record.created_at,
            updated_at=now,
            phase_assignments=record.phase_assignments,
        )
