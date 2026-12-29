"""Layer: Application
Responsibility: Define immutable DTOs for task backlog creation, updates, and listing.
Dependencies: Standard library dataclasses and Domain workflow states.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final

from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.backlog import PhaseAssignment

_EMPTY_PHASE_ASSIGNMENTS: Final[Mapping[str, PhaseAssignment]] = MappingProxyType({})


class _UnsetType:
    """Sentinel distinguishing omitted update fields from explicit None."""


UNSET: Final = _UnsetType()


@dataclass(frozen=True)
class CreateTaskInput:
    task_id: str
    title: str
    description: str
    acceptance_criteria: tuple[str, ...]
    definition_of_done: str
    repository: str
    requested_effort: str
    risk_level: str
    require_verified_effort: bool
    context_paths: tuple[str, ...]
    allowed_write_paths: tuple[str, ...] | None = None
    parent_task_id: str | None = None
    depends_on: tuple[str, ...] = ()
    priority: int = 100
    branch: str | None = None
    base_sha: str | None = None
    authorize: bool = False
    allow_protected_paths: bool = False
    phase_assignments: Mapping[str, PhaseAssignment | Mapping[str, object]] | None = (
        None
    )


@dataclass(frozen=True)
class UpdateTaskInput:
    task_id: str
    title: str | _UnsetType = UNSET
    description: str | _UnsetType = UNSET
    acceptance_criteria: tuple[str, ...] | _UnsetType = UNSET
    definition_of_done: str | _UnsetType = UNSET
    requested_effort: str | _UnsetType = UNSET
    risk_level: str | _UnsetType = UNSET
    context_paths: tuple[str, ...] | _UnsetType = UNSET
    allowed_write_paths: tuple[str, ...] | None | _UnsetType = UNSET
    parent_task_id: str | None | _UnsetType = UNSET
    depends_on: tuple[str, ...] | _UnsetType = UNSET
    priority: int | _UnsetType = UNSET
    branch: str | None | _UnsetType = UNSET
    base_sha: str | None | _UnsetType = UNSET
    authorize: bool = False
    allow_protected_paths: bool = False
    phase_assignments: (
        Mapping[str, PhaseAssignment | Mapping[str, object]] | None | _UnsetType
    ) = UNSET


@dataclass(frozen=True)
class ListTasksInput:
    status: str | WorkflowStatus | None = None
    parent_task_id: str | None = None
    include_terminal: bool = False
    limit: int | None = None


@dataclass(frozen=True)
class ReopenBlockedTaskInput:
    task_id: str
    reason: str


@dataclass(frozen=True)
class ResumeTaskInput:
    task_id: str
    resume_mode: str
    reason: str
    add_allowed_write_paths: tuple[str, ...] = ()
    phase_assignments: Mapping[str, PhaseAssignment | Mapping[str, object]] | None = (
        None
    )
    owner_confirmed_protected_paths: bool = False
    owner_confirmed_extra_review: bool = False


@dataclass(frozen=True)
class TaskBacklogRecord:
    task_id: str
    title: str
    description: str
    acceptance_criteria: tuple[str, ...]
    definition_of_done: str
    repository: str
    branch: str | None
    base_sha: str | None
    requested_effort: str
    risk_level: str
    require_verified_effort: bool
    context_paths: tuple[str, ...]
    allowed_write_paths: tuple[str, ...]
    parent_task_id: str | None
    depends_on: tuple[str, ...]
    priority: int
    status: WorkflowStatus
    created_at: float
    updated_at: float
    synthetic: bool = False
    phase_assignments: Mapping[str, PhaseAssignment] = field(
        default_factory=lambda: _EMPTY_PHASE_ASSIGNMENTS
    )
    current_head_sha: str | None = None


@dataclass(frozen=True)
class TaskSummary:
    task_id: str
    title: str
    status: WorkflowStatus
    repository: str
    branch: str | None
    base_sha: str | None
    requested_effort: str
    risk_level: str
    priority: int
    parent_task_id: str | None
    depends_on: tuple[str, ...]
    dependencies_met: bool
    allowed_write_paths: tuple[str, ...]
    created_at: float
    updated_at: float
    phase_assignments: Mapping[str, PhaseAssignment] = field(
        default_factory=lambda: _EMPTY_PHASE_ASSIGNMENTS
    )
    suggested_missing_paths: tuple[str, ...] = ()
    suggested_missing_source_paths: tuple[str, ...] = ()
    suggested_missing_test_paths: tuple[str, ...] = ()
    auto_added_test_paths: tuple[str, ...] = ()
    protected_paths_warning: tuple[str, ...] = ()


@dataclass(frozen=True)
class TaskDetails:
    task_id: str
    status: WorkflowStatus
    current_head_sha: str | None
    priority: int
    parent_task_id: str | None
    max_review_rounds: int
    completed_review_rounds: int
    created_at: float
    updated_at: float
    title: str
    description: str
    acceptance_criteria: tuple[str, ...]
    definition_of_done: str
    repository: str
    branch: str | None
    base_sha: str | None
    requested_effort: str
    risk_level: str
    require_verified_effort: bool
    context_paths: tuple[str, ...]
    allowed_write_paths: tuple[str, ...]
    synthetic: bool
    depends_on: tuple[str, ...]
    dependencies_met: bool
    phase_assignments: Mapping[str, PhaseAssignment] = field(
        default_factory=lambda: _EMPTY_PHASE_ASSIGNMENTS
    )
