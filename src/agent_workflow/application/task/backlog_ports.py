"""Layer: Application
Responsibility: Declare persistence and read-only query ports for task backlog use cases.
Dependencies: Application task backlog DTOs and Domain workflow states.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from agent_workflow.application.task.backlog_dtos import (
    TaskBacklogRecord,
    TaskDetails,
    TaskSummary,
)
from agent_workflow.domain.states import WorkflowStatus


class ITaskBacklogRepository(Protocol):
    def acquire_backlog_lock(self) -> None:
        """Serialize concurrent backlog hierarchy/dependency mutations in this transaction."""
        ...

    def exists(self, task_id: str) -> bool: ...

    def get_for_update(self, task_id: str) -> TaskBacklogRecord | None: ...

    def existing_task_ids(self, task_ids: Sequence[str]) -> frozenset[str]: ...

    def list_parent_links(self) -> dict[str, str | None]: ...

    def list_dependency_edges(self) -> dict[str, tuple[str, ...]]: ...

    def get_task_statuses(
        self, task_ids: Sequence[str]
    ) -> dict[str, WorkflowStatus]: ...

    def create(
        self, record: TaskBacklogRecord, event_action: str, now: float
    ) -> None: ...

    def update(
        self,
        record: TaskBacklogRecord,
        previous_status: WorkflowStatus,
        event_action: str,
        now: float,
    ) -> None: ...


class ITaskBacklogReader(Protocol):
    def list_tasks(
        self,
        *,
        status: WorkflowStatus | None = None,
        parent_task_id: str | None = None,
        include_terminal: bool = False,
        limit: int | None = None,
    ) -> tuple[TaskSummary, ...]: ...

    def get_task(self, task_id: str) -> TaskDetails | None: ...


class ITaskReopenRepository(Protocol):
    def get_for_update(self, task_id: str) -> TaskBacklogRecord | None: ...

    def lock_open_dispatch_statuses(self, task_id: str) -> tuple[str, ...]: ...

    def reopen_from_blocked(
        self,
        task_id: str,
        previous_status: WorkflowStatus,
        reason: str,
        now: float,
    ) -> int: ...

    def get_task_statuses(
        self, task_ids: Sequence[str]
    ) -> dict[str, WorkflowStatus]: ...


class ITaskResumeRepository(Protocol):
    def get_for_update(self, task_id: str) -> TaskBacklogRecord | None: ...

    def lock_open_dispatch_statuses(self, task_id: str) -> tuple[str, ...]: ...

    def latest_dispatch_error_code(self, task_id: str) -> str | None: ...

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
    ) -> None: ...

    def get_task_statuses(
        self, task_ids: Sequence[str]
    ) -> dict[str, WorkflowStatus]: ...
