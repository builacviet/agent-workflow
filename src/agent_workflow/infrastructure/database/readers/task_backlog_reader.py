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
from agent_workflow.application.task.backlog_dtos import TaskSummary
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


class PostgresTaskBacklogReader:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list_tasks(
        self,
        *,
        status: WorkflowStatus | None = None,
        parent_task_id: str | None = None,
    ) -> tuple[TaskSummary, ...]:
        stmt = select(Task)
        if status is not None:
            stmt = stmt.where(Task.status == status.value)
        if parent_task_id is not None:
            stmt = stmt.where(Task.parent_task_id == parent_task_id)
        stmt = stmt.order_by(
            Task.priority.asc(), Task.created_at.asc(), Task.task_id.asc()
        )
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
                dep_statuses.get(dep_id) == WorkflowStatus.APPROVED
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
