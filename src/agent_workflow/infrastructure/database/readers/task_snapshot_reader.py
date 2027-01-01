"""Layer: Infrastructure
Responsibility: Read task contracts, dispatches, CI observations and task events without writes.
Dependencies: SQLAlchemy models, Application review results and diagnostic contracts.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from agent_workflow.application.exceptions import CorruptedPersistenceDataError
from agent_workflow.application.review.dtos import ReviewContextSnapshot, ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextInput,
)
from agent_workflow.application.review.use_cases.get_review_result import (
    GetReviewResultUseCase,
)
from agent_workflow.contracts.error_codes import (
    ERROR_CATALOG,
    WorkflowErrorCode,
    classify_error_detail,
)
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import CiVerdict, DispatchStatus, WorkflowStatus
from agent_workflow.infrastructure.database.models import (
    AgentDispatch,
    CIObservation,
    CITask,
    Task,
    TaskDependency,
    TaskEvent,
)
from agent_workflow.infrastructure.database.readers.task_backlog_reader import (
    _parse_details_metadata,
)
from agent_workflow.infrastructure.database.repositories.review_repository import (
    SqlAlchemyReviewRepository,
)
from agent_workflow.observability.redaction import sanitize_log_text


@dataclass(frozen=True)
class DispatchBannerDetail:
    dispatch_id: str
    role: str
    phase: str
    status: str
    round_number: int | None
    input_sha: str | None
    result_sha: str | None
    deadline: float
    detail: str
    error_code: str | None = None


@dataclass(frozen=True)
class CISummary:
    pr_number: int
    head_sha: str
    verdict: str
    repair_heads: int
    pr_checked_at: float | None
    latest_observation_reason: str | None
    latest_observation_at: str | None


@dataclass(frozen=True)
class TaskDetail:
    task_id: str
    title: str
    description: str
    acceptance_criteria: tuple[str, ...]
    definition_of_done: str
    repository: str
    branch: str | None
    base_sha: str | None
    current_head_sha: str | None
    requested_effort: str
    risk_level: str
    require_verified_effort: bool
    max_review_rounds: int
    completed_review_rounds: int
    status: str
    priority: int
    parent_task_id: str | None
    depends_on: tuple[str, ...]
    context_paths: tuple[str, ...]
    allowed_write_paths: tuple[str, ...]
    phase_assignments: dict[str, dict[str, str]]
    created_at: float
    updated_at: float
    synthetic: bool
    latest_dispatch: DispatchBannerDetail | None
    ci_summary: CISummary | None
    recent_dispatches: tuple[DispatchBannerDetail, ...] = ()
    task_events: tuple[TaskEventItem, ...] = ()
    review: dict | None = None
    error_info: dict | None = None


@dataclass(frozen=True)
class TaskEventItem:
    event_id: int
    task_id: str
    previous_status: str | None
    next_status: str
    action: str
    sha: str | None
    timestamp: float


def _read_task_detail(session: Session, task_id: str) -> TaskDetail | None:
    row = session.get(Task, task_id)
    if row is None:
        return None
    metadata = _parse_details_metadata(row.metadata_text)
    dep_rows = (
        session.execute(
            select(TaskDependency.depends_on_task_id)
            .where(TaskDependency.task_id == task_id)
            .order_by(TaskDependency.depends_on_task_id.asc())
        )
        .scalars()
        .all()
    )
    dispatch_rows = (
        session.execute(
            select(AgentDispatch)
            .where(AgentDispatch.task_id == task_id)
            .order_by(AgentDispatch.deadline.desc(), AgentDispatch.dispatch_id.desc())
            .limit(5)
        )
        .scalars()
        .all()
    )
    dispatches = tuple(
        DispatchBannerDetail(
            dispatch_id=dispatch_row.dispatch_id,
            role=dispatch_row.role,
            phase=dispatch_row.phase,
            status=DispatchStatus(dispatch_row.status).value,
            round_number=dispatch_row.round_number,
            input_sha=dispatch_row.input_sha,
            result_sha=dispatch_row.result_sha,
            deadline=float(dispatch_row.deadline),
            detail=sanitize_log_text(dispatch_row.detail or "", max_length=1000),
            error_code=dispatch_row.error_code,
        )
        for dispatch_row in dispatch_rows
    )
    latest_dispatch = dispatches[0] if dispatches else None

    ci_row = session.get(CITask, task_id)
    ci_summary: CISummary | None = None
    if ci_row is not None:
        obs_row = (
            session.execute(
                select(CIObservation)
                .where(CIObservation.task_id == task_id)
                .order_by(CIObservation.id.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )
        ci_summary = CISummary(
            pr_number=ci_row.pr_number,
            head_sha=ci_row.head_sha,
            verdict=CiVerdict(ci_row.verdict).value,
            repair_heads=ci_row.repair_heads,
            pr_checked_at=ci_row.pr_checked_at,
            latest_observation_reason=(
                sanitize_log_text(obs_row.reason, max_length=500)
                if obs_row is not None
                else None
            ),
            latest_observation_at=obs_row.observed_at if obs_row is not None else None,
        )

    phase_assignments = {
        phase: {
            key: str(value) for key, value in asdict(spec).items() if value is not None
        }
        for phase, spec in metadata["phase_assignments"].items()
    }

    return TaskDetail(
        task_id=row.task_id,
        title=str(metadata.get("title", "")),
        description=str(metadata.get("description", "")),
        acceptance_criteria=tuple(
            str(x) for x in metadata.get("acceptance_criteria", [])
        ),
        definition_of_done=str(metadata.get("definition_of_done", "")),
        repository=row.repository,
        branch=row.branch,
        base_sha=row.base_sha,
        current_head_sha=row.current_head_sha,
        requested_effort=row.requested_effort,
        risk_level=str(metadata.get("risk_level", "")),
        require_verified_effort=bool(row.require_verified_effort),
        max_review_rounds=row.max_review_rounds,
        completed_review_rounds=row.completed_review_rounds,
        status=WorkflowStatus(row.status).value,
        priority=row.priority,
        parent_task_id=row.parent_task_id,
        depends_on=tuple(dep_rows),
        context_paths=tuple(str(x) for x in metadata.get("context_paths", [])),
        allowed_write_paths=tuple(
            str(x) for x in metadata.get("allowed_write_paths", [])
        ),
        phase_assignments=phase_assignments,
        created_at=float(row.created_at),
        updated_at=float(row.updated_at),
        synthetic=bool(metadata.get("synthetic", False)),
        latest_dispatch=latest_dispatch,
        ci_summary=ci_summary,
        recent_dispatches=dispatches,
        task_events=tuple(
            reversed(_read_task_events(session, task_id=task_id, limit=20))
        ),
    )


def _read_task_events(
    session: Session,
    *,
    task_id: str | None = None,
    since_event_id: int = 0,
    limit: int = 50,
) -> tuple[TaskEventItem, ...]:
    query = select(TaskEvent)
    if task_id is not None:
        query = query.where(TaskEvent.task_id == task_id)
    rows = (
        session.execute(
            query.where(TaskEvent.event_id > since_event_id)
            .order_by(
                TaskEvent.event_id.desc() if task_id else TaskEvent.event_id.asc()
            )
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return tuple(
        TaskEventItem(
            event_id=row.event_id,
            task_id=row.task_id,
            previous_status=row.previous_status,
            next_status=row.next_status,
            action=row.action,
            sha=row.sha,
            timestamp=float(row.timestamp),
        )
        for row in rows
    )


def dispatch_error_info(dispatch: DispatchBannerDetail | None) -> dict:
    spec = classify_error_detail(dispatch.detail if dispatch else None)
    if dispatch and dispatch.error_code:
        try:
            spec = ERROR_CATALOG[WorkflowErrorCode(dispatch.error_code)]
        except ValueError:
            pass
    return asdict(spec)


@dataclass(frozen=True)
class TaskLifecycle:
    created_at: float
    updated_at: float
    status: str


def _validate_task_id(task_id: str) -> None:
    if not isinstance(task_id, str) or not re.fullmatch(
        r"[A-Za-z0-9._-]{1,128}", task_id
    ):
        raise BusinessRuleError("invalid task_id format")


class TaskSnapshotReader:
    """Read a bounded task snapshot; the caller owns the session lifetime."""

    def __init__(
        self, session: Session, review_use_case: GetReviewResultUseCase | None = None
    ) -> None:
        self._session = session
        self._review_use_case = review_use_case

    def read(self, task_id: str, *, include_review: bool = True) -> TaskDetail | None:
        _validate_task_id(task_id)
        try:
            detail = _read_task_detail(self._session, task_id)
        except (TypeError, ValueError):
            raise CorruptedPersistenceDataError(
                "invalid persisted task snapshot"
            ) from None
        if detail is None:
            return None
        review = (
            read_review_summary(self._review_use_case, task_id)
            if include_review and self._review_use_case is not None
            else None
        )
        return replace(
            detail,
            review=review,
            error_info=dispatch_error_info(detail.latest_dispatch)
            if detail.latest_dispatch is not None
            or detail.status in {"BLOCKED", "ESCALATED"}
            else None,
        )

    def read_lifecycle(self, task_id: str) -> TaskLifecycle | None:
        """Read only the task row needed to scope a log poll."""
        _validate_task_id(task_id)
        row = self._session.get(Task, task_id)
        if row is None:
            return None
        try:
            return TaskLifecycle(
                created_at=float(row.created_at),
                updated_at=float(row.updated_at),
                status=WorkflowStatus(row.status).value,
            )
        except (TypeError, ValueError):
            raise CorruptedPersistenceDataError(
                "invalid persisted task lifecycle"
            ) from None

    def read_events(
        self, *, since_event_id: int = 0, limit: int = 50
    ) -> tuple[TaskEventItem, ...]:
        return _read_task_events(
            self._session, since_event_id=since_event_id, limit=limit
        )


def read_review_summary(use_case: GetReviewResultUseCase, task_id: str) -> dict:
    result = use_case.execute(GetReviewContextInput(task_id))
    latest = (
        result.context.previous_reviews[-1] if result.context.previous_reviews else None
    )
    return {
        "verdict": result.context.previous_verdict,
        "escalation_reason": sanitize_log_text(
            result.escalation_reason, max_length=2000
        )
        if result.escalation_reason
        else None,
        "findings": [
            {
                key: sanitize_log_text(value, max_length=4000)
                if isinstance(value, str)
                else value
                for key, value in asdict(item).items()
            }
            for item in latest.findings
        ]
        if latest
        else [],
        "prior_resolutions": [
            tuple(sanitize_log_text(value, max_length=4000) for value in pair)
            for pair in latest.prior_resolutions
        ]
        if latest
        else [],
    }


class TaskSnapshotReviewReader:
    """Read review history for every task status, including reopened DRAFT tasks."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def read(self, task_id: str) -> ReviewContextSnapshot | None:
        _validate_task_id(task_id)
        row = self._session.get(Task, task_id)
        if row is None:
            return None
        metadata = _parse_details_metadata(row.metadata_text)
        task = ReviewTask(
            task_id=row.task_id,
            repository=row.repository,
            branch=row.branch,
            base_sha=row.base_sha,
            current_head_sha=row.current_head_sha,
            requested_effort=row.requested_effort,
            require_verified_effort=bool(row.require_verified_effort),
            max_review_rounds=row.max_review_rounds,
            completed_review_rounds=row.completed_review_rounds,
            status=WorkflowStatus(row.status),
            created_at=float(row.created_at),
            updated_at=float(row.updated_at),
            context_paths=metadata["context_paths"],
            spec_json=row.metadata_text,
        )
        reviews = SqlAlchemyReviewRepository(self._session)
        return ReviewContextSnapshot(
            task=task,
            previous_reviews=reviews.list_reviews(task_id),
            events=reviews.list_events(task_id),
        )
