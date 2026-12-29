"""Layer: Infrastructure
Responsibility: Read ordered task backlog summaries and dependency readiness from a Session.
Dependencies: Application task backlog DTOs, PostgreSQL models, and SQLAlchemy Session.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from agent_workflow.application.exceptions import CorruptedPersistenceDataError
from agent_workflow.application.task.backlog_dtos import TaskDetails, TaskSummary
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.backlog import (
    PhaseAssignment,
    validate_phase_assignments,
)
from agent_workflow.infrastructure.database.models import Task, TaskDependency


def _parse_summary_metadata(
    metadata_text: str,
) -> tuple[str, str, tuple[str, ...], Mapping[str, PhaseAssignment]]:
    try:
        metadata = json.loads(metadata_text)
        if not isinstance(metadata, dict):
            raise TypeError
        title = metadata["title"]
        risk_level = metadata.get("risk_level", "")
        allowed_write_paths = metadata.get("allowed_write_paths", [])
        raw_phase_assignments = metadata.get("phase_assignments", {})
        if (
            not isinstance(title, str)
            or not isinstance(risk_level, str)
            or not isinstance(allowed_write_paths, list)
            or not all(isinstance(path, str) for path in allowed_write_paths)
            or not isinstance(raw_phase_assignments, dict)
        ):
            raise TypeError
        phase_assignments = validate_phase_assignments(raw_phase_assignments)
    except (KeyError, TypeError, ValueError, RecursionError, BusinessRuleError):
        raise CorruptedPersistenceDataError("invalid persisted task metadata") from None
    return title, risk_level, tuple(allowed_write_paths), phase_assignments


def _parse_details_metadata(metadata_text: str) -> dict[str, object]:
    try:
        metadata = json.loads(metadata_text)
        if not isinstance(metadata, dict):
            raise TypeError
        title = metadata["title"]
        description = metadata.get("description", "")
        acceptance_criteria = metadata.get("acceptance_criteria", [])
        definition_of_done = metadata.get("definition_of_done", "")
        risk_level = metadata.get("risk_level", "")
        require_verified_effort = metadata.get("require_verified_effort", False)
        context_paths = metadata.get("context_paths", [])
        allowed_write_paths = metadata.get("allowed_write_paths", [])
        raw_phase_assignments = metadata.get("phase_assignments", {})
        synthetic = metadata.get("synthetic", False)
        if (
            not isinstance(title, str)
            or not isinstance(description, str)
            or not isinstance(acceptance_criteria, list)
            or not all(isinstance(item, str) for item in acceptance_criteria)
            or not isinstance(definition_of_done, str)
            or not isinstance(risk_level, str)
            or type(require_verified_effort) is not bool
            or not isinstance(context_paths, list)
            or not all(isinstance(path, str) for path in context_paths)
            or not isinstance(allowed_write_paths, list)
            or not all(isinstance(path, str) for path in allowed_write_paths)
            or not isinstance(raw_phase_assignments, dict)
            or type(synthetic) is not bool
        ):
            raise TypeError
        phase_assignments = validate_phase_assignments(raw_phase_assignments)
    except (KeyError, TypeError, ValueError, RecursionError, BusinessRuleError):
        raise CorruptedPersistenceDataError("invalid persisted task metadata") from None
    return {
        "title": title,
        "description": description,
        "acceptance_criteria": tuple(acceptance_criteria),
        "definition_of_done": definition_of_done,
        "risk_level": risk_level,
        "require_verified_effort": require_verified_effort,
        "context_paths": tuple(context_paths),
        "allowed_write_paths": tuple(allowed_write_paths),
        "phase_assignments": phase_assignments,
        "synthetic": synthetic,
    }


class PostgresTaskBacklogReader:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list_tasks(
        self,
        *,
        status: WorkflowStatus | None = None,
        parent_task_id: str | None = None,
        include_terminal: bool = False,
        limit: int | None = None,
    ) -> tuple[TaskSummary, ...]:
        if limit is not None and (type(limit) is not int or limit <= 0):
            raise ValueError("limit must be a positive integer")
        stmt = select(Task)
        if status is not None:
            stmt = stmt.where(Task.status == status.value)
        elif not include_terminal:
            stmt = stmt.where(
                Task.status.notin_(
                    (WorkflowStatus.MERGED.value, WorkflowStatus.CANCELLED.value)
                )
            )
        if parent_task_id is not None:
            stmt = stmt.where(Task.parent_task_id == parent_task_id)
        stmt = stmt.order_by(
            Task.priority.asc(), Task.created_at.asc(), Task.task_id.asc()
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = list(self._session.scalars(stmt))
        if not rows:
            return ()

        task_ids = [row.task_id for row in rows]
        dep_rows = self._session.execute(
            select(TaskDependency.task_id, TaskDependency.depends_on_task_id)
            .where(TaskDependency.task_id.in_(task_ids))
            .order_by(
                TaskDependency.task_id.asc(),
                TaskDependency.depends_on_task_id.asc(),
            )
        ).all()

        deps_by_task: dict[str, list[str]] = {}
        all_dep_ids: set[str] = set()
        for task_id, dep_id in dep_rows:
            deps_by_task.setdefault(task_id, []).append(dep_id)
            all_dep_ids.add(dep_id)

        dep_statuses: dict[str, WorkflowStatus] = {}
        if all_dep_ids:
            status_rows = self._session.execute(
                select(Task.task_id, Task.status).where(Task.task_id.in_(all_dep_ids))
            ).all()
            dep_statuses = {
                task_id: WorkflowStatus(task_status)
                for task_id, task_status in status_rows
            }

        summaries: list[TaskSummary] = []
        for row in rows:
            title, risk_level, allowed_write_paths, phase_assignments = (
                _parse_summary_metadata(row.metadata_text)
            )
            depends_on = tuple(deps_by_task.get(row.task_id, ()))
            dependencies_met = all(
                dep_statuses.get(dep_id) == WorkflowStatus.MERGED
                for dep_id in depends_on
            )
            summaries.append(
                TaskSummary(
                    task_id=row.task_id,
                    title=title,
                    status=WorkflowStatus(row.status),
                    repository=row.repository,
                    branch=row.branch,
                    base_sha=row.base_sha,
                    requested_effort=row.requested_effort,
                    risk_level=risk_level,
                    priority=row.priority,
                    parent_task_id=row.parent_task_id,
                    depends_on=depends_on,
                    dependencies_met=dependencies_met,
                    allowed_write_paths=allowed_write_paths,
                    created_at=row.created_at,
                    updated_at=row.updated_at,
                    phase_assignments=phase_assignments,
                )
            )
        return tuple(summaries)

    def get_task(self, task_id: str) -> TaskDetails | None:
        row = self._session.get(Task, task_id)
        if row is None:
            return None
        parsed = _parse_details_metadata(row.metadata_text)
        dep_ids = tuple(
            self._session.scalars(
                select(TaskDependency.depends_on_task_id)
                .where(TaskDependency.task_id == row.task_id)
                .order_by(TaskDependency.depends_on_task_id.asc())
            )
        )
        dependencies_met = True
        if dep_ids:
            status_rows = self._session.execute(
                select(Task.task_id, Task.status).where(Task.task_id.in_(dep_ids))
            ).all()
            dep_statuses = {
                dep_id: WorkflowStatus(dep_status) for dep_id, dep_status in status_rows
            }
            dependencies_met = all(
                dep_statuses.get(dep_id) == WorkflowStatus.MERGED for dep_id in dep_ids
            )
        return TaskDetails(
            task_id=row.task_id,
            status=WorkflowStatus(row.status),
            current_head_sha=row.current_head_sha,
            priority=row.priority,
            parent_task_id=row.parent_task_id,
            max_review_rounds=row.max_review_rounds,
            completed_review_rounds=row.completed_review_rounds,
            created_at=row.created_at,
            updated_at=row.updated_at,
            title=parsed["title"],
            description=parsed["description"],
            acceptance_criteria=parsed["acceptance_criteria"],
            definition_of_done=parsed["definition_of_done"],
            repository=row.repository,
            branch=row.branch,
            base_sha=row.base_sha,
            requested_effort=row.requested_effort,
            risk_level=parsed["risk_level"],
            require_verified_effort=parsed["require_verified_effort"],
            context_paths=parsed["context_paths"],
            allowed_write_paths=parsed["allowed_write_paths"],
            synthetic=parsed["synthetic"],
            depends_on=dep_ids,
            dependencies_met=dependencies_met,
            phase_assignments=parsed["phase_assignments"],
        )
