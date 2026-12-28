"""Layer: Infrastructure
Responsibility: Persist task backlog records, dependencies, and events in the caller's Session.
Dependencies: Application task backlog DTOs, PostgreSQL models, lock keys, and SQLAlchemy Session.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session

from agent_workflow.application.exceptions import CorruptedPersistenceDataError
from agent_workflow.application.task.backlog_dtos import TaskBacklogRecord
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import DispatchStatus, WorkflowStatus
from agent_workflow.domain.task.backlog import validate_phase_assignments
from agent_workflow.infrastructure.database.lock_keys import (
    WORKFLOW_LOCK_NAMESPACE,
    TransactionLockDomain,
)
from agent_workflow.infrastructure.database.models import (
    AgentDispatch,
    Task,
    TaskDependency,
    TaskEvent,
)


def _encode_metadata(record: TaskBacklogRecord) -> str:
    payload = {
        "task_id": record.task_id,
        "title": record.title,
        "description": record.description,
        "acceptance_criteria": list(record.acceptance_criteria),
        "definition_of_done": record.definition_of_done,
        "repository": record.repository,
        "branch": record.branch,
        "base_sha": record.base_sha,
        "requested_effort": record.requested_effort,
        "risk_level": record.risk_level,
        "require_verified_effort": record.require_verified_effort,
        "context_paths": list(record.context_paths),
        "allowed_write_paths": list(record.allowed_write_paths),
        "phase_assignments": {
            key: {
                "agent": value.agent,
                "provider": value.provider,
                "model": value.model,
                "effort": value.effort,
            }
            for key, value in sorted(record.phase_assignments.items())
        },
        "synthetic": record.synthetic,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _decode_record(row: Task, depends_on: tuple[str, ...]) -> TaskBacklogRecord:
    try:
        metadata = json.loads(row.metadata_text)
        if not isinstance(metadata, dict):
            raise TypeError
        title = metadata["title"]
        description = metadata["description"]
        acceptance_criteria = metadata["acceptance_criteria"]
        definition_of_done = metadata["definition_of_done"]
        risk_level = metadata["risk_level"]
        context_paths = metadata["context_paths"]
        allowed_write_paths = metadata.get("allowed_write_paths", [])
        raw_phase_assignments = metadata.get("phase_assignments", {})
        synthetic = metadata.get("synthetic", False)
        if (
            not isinstance(title, str)
            or not isinstance(description, str)
            or not isinstance(definition_of_done, str)
            or not isinstance(risk_level, str)
            or not isinstance(acceptance_criteria, list)
            or not all(isinstance(item, str) for item in acceptance_criteria)
            or not isinstance(context_paths, list)
            or not all(isinstance(item, str) for item in context_paths)
            or not isinstance(allowed_write_paths, list)
            or not all(isinstance(item, str) for item in allowed_write_paths)
            or not isinstance(raw_phase_assignments, dict)
            or not isinstance(synthetic, bool)
        ):
            raise TypeError
        phase_assignments = validate_phase_assignments(raw_phase_assignments)
        status = WorkflowStatus(row.status)
    except (KeyError, TypeError, ValueError, RecursionError, BusinessRuleError):
        raise CorruptedPersistenceDataError("invalid persisted backlog task") from None

    return TaskBacklogRecord(
        task_id=row.task_id,
        title=title,
        description=description,
        acceptance_criteria=tuple(acceptance_criteria),
        definition_of_done=definition_of_done,
        repository=row.repository,
        branch=row.branch,
        base_sha=row.base_sha,
        requested_effort=row.requested_effort,
        risk_level=risk_level,
        require_verified_effort=bool(row.require_verified_effort),
        context_paths=tuple(context_paths),
        allowed_write_paths=tuple(allowed_write_paths),
        parent_task_id=row.parent_task_id,
        depends_on=depends_on,
        priority=row.priority,
        status=status,
        created_at=row.created_at,
        updated_at=row.updated_at,
        synthetic=synthetic,
        phase_assignments=phase_assignments,
        current_head_sha=row.current_head_sha,
    )


class PostgresTaskBacklogRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def acquire_backlog_lock(self) -> None:
        self._session.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :domain)"),
            {
                "ns": WORKFLOW_LOCK_NAMESPACE,
                "domain": int(TransactionLockDomain.TASK_BACKLOG),
            },
        )

    def exists(self, task_id: str) -> bool:
        return (
            self._session.scalar(select(Task.task_id).where(Task.task_id == task_id))
            is not None
        )

    def get_for_update(self, task_id: str) -> TaskBacklogRecord | None:
        row = self._session.scalar(
            select(Task).where(Task.task_id == task_id).with_for_update()
        )
        if row is None:
            return None
        depends_on = tuple(
            self._session.scalars(
                select(TaskDependency.depends_on_task_id)
                .where(TaskDependency.task_id == task_id)
                .order_by(TaskDependency.depends_on_task_id.asc())
            )
        )
        return _decode_record(row, depends_on)

    def existing_task_ids(self, task_ids: Sequence[str]) -> frozenset[str]:
        unique_ids = tuple(dict.fromkeys(task_ids))
        if not unique_ids:
            return frozenset()
        return frozenset(
            self._session.scalars(
                select(Task.task_id).where(Task.task_id.in_(unique_ids))
            )
        )

    def list_parent_links(self) -> dict[str, str | None]:
        rows = self._session.execute(select(Task.task_id, Task.parent_task_id)).all()
        return {task_id: parent_id for task_id, parent_id in rows}

    def list_dependency_edges(self) -> dict[str, tuple[str, ...]]:
        rows = self._session.execute(
            select(TaskDependency.task_id, TaskDependency.depends_on_task_id).order_by(
                TaskDependency.task_id.asc(),
                TaskDependency.depends_on_task_id.asc(),
            )
        ).all()
        edges: dict[str, list[str]] = {}
        for task_id, dep_id in rows:
            edges.setdefault(task_id, []).append(dep_id)
        return {task_id: tuple(deps) for task_id, deps in edges.items()}

    def get_task_statuses(self, task_ids: Sequence[str]) -> dict[str, WorkflowStatus]:
        unique_ids = tuple(dict.fromkeys(task_ids))
        if not unique_ids:
            return {}
        rows = self._session.execute(
            select(Task.task_id, Task.status).where(Task.task_id.in_(unique_ids))
        ).all()
        return {task_id: WorkflowStatus(status) for task_id, status in rows}

    def create(self, record: TaskBacklogRecord, event_action: str, now: float) -> None:
        task = Task(
            task_id=record.task_id,
            metadata_text=_encode_metadata(record),
            repository=record.repository,
            branch=record.branch,
            base_sha=record.base_sha,
            requested_effort=record.requested_effort,
            require_verified_effort=int(record.require_verified_effort),
            status=record.status.value,
            priority=record.priority,
            parent_task_id=record.parent_task_id,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )
        task.events.append(
            TaskEvent(
                next_status=record.status.value,
                action=event_action,
                timestamp=now,
                metadata_text="{}",
            )
        )
        self._session.add(task)
        self._session.flush()
        for dep_id in record.depends_on:
            self._session.add(
                TaskDependency(task_id=record.task_id, depends_on_task_id=dep_id)
            )
        self._session.flush()

    def update(
        self,
        record: TaskBacklogRecord,
        previous_status: WorkflowStatus,
        event_action: str,
        now: float,
    ) -> None:
        self._session.execute(
            update(Task)
            .where(Task.task_id == record.task_id)
            .values(
                metadata_text=_encode_metadata(record),
                branch=record.branch,
                base_sha=record.base_sha,
                requested_effort=record.requested_effort,
                status=record.status.value,
                priority=record.priority,
                parent_task_id=record.parent_task_id,
                updated_at=record.updated_at,
            )
        )
        self._session.execute(
            delete(TaskDependency).where(TaskDependency.task_id == record.task_id)
        )
        for dep_id in record.depends_on:
            self._session.add(
                TaskDependency(task_id=record.task_id, depends_on_task_id=dep_id)
            )
        self._session.add(
            TaskEvent(
                task_id=record.task_id,
                previous_status=previous_status.value,
                next_status=record.status.value,
                action=event_action,
                timestamp=now,
                metadata_text="{}",
            )
        )
        self._session.flush()

    def lock_open_dispatch_statuses(self, task_id: str) -> tuple[str, ...]:
        return tuple(
            self._session.scalars(
                select(AgentDispatch.status)
                .where(
                    AgentDispatch.task_id == task_id,
                    AgentDispatch.status.in_(
                        (
                            DispatchStatus.ACTIVE.value,
                            DispatchStatus.BLOCKED.value,
                            DispatchStatus.PRE_PUBLISH_BLOCKED.value,
                        )
                    ),
                )
                .with_for_update()
            )
        )

    def reopen_from_blocked(
        self,
        task_id: str,
        previous_status: WorkflowStatus,
        reason: str,
        now: float,
    ) -> int:
        dispatch_result = self._session.execute(
            update(AgentDispatch)
            .where(
                AgentDispatch.task_id == task_id,
                AgentDispatch.status.in_(
                    (
                        DispatchStatus.BLOCKED.value,
                        DispatchStatus.PRE_PUBLISH_BLOCKED.value,
                    )
                ),
            )
            .values(status=DispatchStatus.ACKNOWLEDGED.value, slot=None)
        )
        self._session.execute(
            update(Task)
            .where(Task.task_id == task_id)
            .values(status=WorkflowStatus.DRAFT.value, updated_at=now)
        )
        self._session.add(
            TaskEvent(
                task_id=task_id,
                previous_status=previous_status.value,
                next_status=WorkflowStatus.DRAFT.value,
                action="TASK_REOPENED_FROM_BLOCKED",
                timestamp=now,
                metadata_text=json.dumps(
                    {"reason": reason},
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ),
            )
        )
        self._session.flush()
        return int(dispatch_result.rowcount or 0)

    def resume_task(
        self,
        *,
        record: TaskBacklogRecord,
        previous_status: WorkflowStatus,
        next_status: WorkflowStatus,
        resume_mode: str,
        reason: str,
        now: float,
        added_allowed_write_paths: tuple[str, ...] = (),
        completed_review_rounds: int | None = None,
    ) -> None:
        row = self._session.get(Task, record.task_id)
        if row is None:
            raise BusinessRuleError("unknown task")
        try:
            metadata = json.loads(row.metadata_text)
        except (json.JSONDecodeError, TypeError, RecursionError):
            raise CorruptedPersistenceDataError(
                "invalid persisted backlog task"
            ) from None
        if not isinstance(metadata, dict):
            raise CorruptedPersistenceDataError("invalid persisted backlog task")
        metadata.update(json.loads(_encode_metadata(record)))
        if resume_mode == "retry_publish":
            metadata["resume_mode"] = "retry_publish"
        else:
            metadata.pop("resume_mode", None)
        # Release stale blocked dispatch slots in the same transaction as the task update.
        self._session.execute(
            update(AgentDispatch)
            .where(
                AgentDispatch.task_id == record.task_id,
                AgentDispatch.status.in_(
                    (
                        DispatchStatus.BLOCKED.value,
                        DispatchStatus.PRE_PUBLISH_BLOCKED.value,
                    )
                ),
            )
            .values(status=DispatchStatus.ACKNOWLEDGED.value, slot=None)
        )
        row.status = next_status.value
        row.updated_at = now
        row.metadata_text = json.dumps(
            metadata, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        if completed_review_rounds is not None:
            row.completed_review_rounds = completed_review_rounds
        self._session.add(
            TaskEvent(
                task_id=record.task_id,
                previous_status=previous_status.value,
                next_status=next_status.value,
                action="TASK_RESUMED",
                sha=row.current_head_sha,
                timestamp=now,
                metadata_text=json.dumps(
                    {
                        "resume_mode": resume_mode,
                        "reason": reason,
                        "added_allowed_write_paths": list(added_allowed_write_paths),
                        "completed_review_rounds": completed_review_rounds,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ),
            )
        )
        self._session.flush()
