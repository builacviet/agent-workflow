"""Layer: Infrastructure
Responsibility: Persist CI binding, observations and inbox acknowledgments.
Dependencies: SQLAlchemy Session and domain CI snapshots.
"""

import time
from collections.abc import Callable
from contextlib import AbstractContextManager

from sqlalchemy import case, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql import Select

from agent_workflow.application.exceptions import PersistenceUnavailableError
from agent_workflow.domain.ci_evidence import CiEvidence, PrClosureTarget
from agent_workflow.domain.ci_tracking import CiRecordSnapshot, CiTrackingSnapshot
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import CiVerdict, WorkflowStatus
from agent_workflow.domain.workflow_identity import REPOSITORY, validate_sha
from agent_workflow.infrastructure.database import transaction_options
from agent_workflow.infrastructure.database.json_schemas import (
    encode_task_event_metadata,
)
from agent_workflow.infrastructure.database.lock_keys import (
    WORKFLOW_LOCK_NAMESPACE,
    TransactionLockDomain,
)
from agent_workflow.infrastructure.database.models import (
    AgentDispatch,
    CIObservation,
    CIProcessedDelivery,
    CITask,
    ReviewAttempt,
    Task,
    TaskDependency,
    TaskEvent,
    WebhookInboxRow,
)

_OPERATION_ERROR = "PostgreSQL Controller CI operation failed"
SessionScope = Callable[[], AbstractContextManager[Session]]


class SqlAlchemyCiStateRepository:
    """Persist CI business writes on the Application UoW's Session."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._record_binding: CITask | None = None
        self._tracking_binding: CITask | None = None

    @staticmethod
    def _ready_queued_query() -> Select[tuple[Task]]:
        dependency = aliased(Task)
        unmet = (
            select(TaskDependency.task_id)
            .outerjoin(
                dependency, dependency.task_id == TaskDependency.depends_on_task_id
            )
            .where(
                TaskDependency.task_id == Task.task_id,
                or_(
                    dependency.task_id.is_(None),
                    dependency.status != WorkflowStatus.MERGED,
                ),
            )
            .correlate(Task)
            .exists()
        )
        has_dependencies = (
            select(TaskDependency.task_id)
            .where(TaskDependency.task_id == Task.task_id)
            .correlate(Task)
            .exists()
        )
        busy_tasks = (
            select(Task.task_id)
            .where(
                Task.status.in_(
                    (
                        WorkflowStatus.READY,
                        WorkflowStatus.READY_IN_REVIEW,
                        WorkflowStatus.IN_REVIEW,
                        WorkflowStatus.CHANGES_REQUESTED,
                    )
                )
            )
            .correlate(None)
            .exists()
        )
        # This schema has no separate PR state: a bound APPROVED task remains
        # occupied until API-confirmed closure changes its workflow status.
        pending_merge = (
            select(Task.task_id)
            .join(CITask, CITask.task_id == Task.task_id)
            .where(Task.status == WorkflowStatus.APPROVED)
            .correlate(None)
            .exists()
        )
        active_dispatch = (
            select(AgentDispatch.dispatch_id)
            .where(AgentDispatch.status == "ACTIVE")
            .exists()
        )
        return (
            select(Task)
            .where(
                Task.repository == REPOSITORY,
                Task.status == WorkflowStatus.QUEUED,
                Task.branch.is_not(None),
                Task.branch != "",
                ~unmet,
                ~busy_tasks,
                ~pending_merge,
                ~active_dispatch,
            )
            .order_by(
                case(
                    (or_(Task.parent_task_id.is_not(None), has_dependencies), 0),
                    else_=1,
                ),
                Task.priority.asc(),
                Task.created_at.asc(),
                Task.task_id.asc(),
            )
            .limit(1)
        )

    def has_ready_queued_task(self) -> bool:
        return self._session.scalar(self._ready_queued_query()) is not None

    def promote_ready_queued_task(self, main_head_sha: str) -> str | None:
        """Recheck slot and dependencies, lock at most one candidate, append event."""
        validate_sha(main_head_sha)
        self._session.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :domain)"),
            {
                "ns": WORKFLOW_LOCK_NAMESPACE,
                "domain": int(TransactionLockDomain.TASK_BACKLOG),
            },
        )
        task = self._session.scalar(
            self._ready_queued_query().with_for_update(of=Task, skip_locked=True)
        )
        if task is None:
            return None
        now = time.time()
        task.base_sha = main_head_sha
        task.status = WorkflowStatus.READY
        task.updated_at = now
        self._session.add(
            TaskEvent(
                task_id=task.task_id,
                previous_status=WorkflowStatus.QUEUED,
                next_status=WorkflowStatus.READY,
                action="TASK_PROMOTED_FROM_QUEUED",
                sha=main_head_sha,
                timestamp=now,
                metadata_text=encode_task_event_metadata(
                    {"source": "watch_main_head", "branch": "main"}
                ),
            )
        )
        return task.task_id

    def load_for_tracking(self, task_id: str) -> CiTrackingSnapshot:
        """Lock Task before binding; keep both locked until the Use Case exits."""
        session = self._session
        task = session.get(Task, task_id, with_for_update=True)
        # Fail closed when authorization is absent; no ORM entity escapes.
        if task is None:
            self._tracking_binding = None
            return CiTrackingSnapshot(None, None, None, None, None)
        binding = session.get(CITask, task_id, with_for_update=True)
        self._tracking_binding = binding
        return CiTrackingSnapshot(
            task.status,
            task.repository,
            task.current_head_sha,
            binding.pr_number if binding is not None else None,
            binding.head_sha if binding is not None else None,
        )

    def track(self, task_id: str, pr_number: int, head_sha: str) -> None:
        """Persist a binding authorized by TrackCiTaskUseCase in this transaction."""
        binding = self._tracking_binding
        if binding is not None and binding.task_id == task_id:
            binding.head_sha = head_sha
            binding.verdict = CiVerdict.BLOCKED
            binding.pr_checked_at = None
            return
        self._session.add(
            CITask(
                task_id=task_id,
                pr_number=pr_number,
                head_sha=head_sha,
                verdict=CiVerdict.BLOCKED,
            )
        )

    def load_for_record(self, task_id: str) -> CiRecordSnapshot:
        """Lock Task then binding and read same-SHA failure before inserting."""
        session = self._session
        task = session.get(Task, task_id, with_for_update=True)
        binding = session.get(CITask, task_id, with_for_update=True)
        self._record_binding = binding
        if task is None or binding is None:
            return CiRecordSnapshot(
                task.repository if task is not None else None,
                task.current_head_sha if task is not None else None,
                binding.pr_number if binding is not None else None,
                binding.head_sha if binding is not None else None,
                False,
            )
        failure = (
            select(CIObservation.id)
            .where(
                CIObservation.task_id == task_id,
                CIObservation.head_sha == binding.head_sha,
                CIObservation.verdict == CiVerdict.FAILURE,
            )
            .exists()
        )
        return CiRecordSnapshot(
            task.repository,
            task.current_head_sha,
            binding.pr_number,
            binding.head_sha,
            bool(session.scalar(select(failure))),
        )

    def record(self, evidence: CiEvidence, verdict: str) -> None:
        """Append trusted evidence and update locked binding, no policy decisions."""
        session = self._session
        binding = self._record_binding
        if binding is None:
            raise RuntimeError("CI evidence write requires loaded binding")
        session.add(
            CIObservation(
                task_id=evidence.task_id,
                pr_number=evidence.pr_number,
                head_sha=evidence.expected_head_sha,
                verdict=evidence.verdict,
                reason=evidence.reason,
                check_run_id=evidence.check_run_id,
                observed_at=evidence.observed_at,
                workflow_run_id=evidence.workflow_run_id,
                run_attempt=evidence.run_attempt,
            )
        )
        session.flush()
        binding.verdict = verdict

    def _locked_pr_binding(
        self, target: PrClosureTarget
    ) -> tuple[Task | None, CITask | None]:
        session = self._session
        task = session.get(Task, target.task_id, with_for_update=True)
        binding = session.get(CITask, target.task_id, with_for_update=True)
        if (
            task is None
            or binding is None
            or task.repository != REPOSITORY
            or task.branch != target.branch
            or task.current_head_sha != target.head_sha
            or binding.pr_number != target.pr_number
            or binding.head_sha != target.head_sha
        ):
            return None, None
        return task, binding

    def record_pr_open(self, target: PrClosureTarget) -> bool:
        task, binding = self._locked_pr_binding(target)
        if task is None or binding is None:
            return False
        if task.status not in {WorkflowStatus.MERGED, WorkflowStatus.CANCELLED}:
            binding.pr_checked_at = time.time()
        return True

    def _promote_queued_children(
        self,
        parent_task_id: str,
        pr_number: int,
        merge_commit_sha: str,
        now: float,
    ) -> None:
        session = self._session
        queued_children = list(
            session.scalars(
                select(Task)
                .join(TaskDependency, TaskDependency.task_id == Task.task_id)
                .where(
                    TaskDependency.depends_on_task_id == parent_task_id,
                    Task.status == WorkflowStatus.QUEUED.value,
                )
                .order_by(Task.task_id.asc())
                .with_for_update(of=Task)
            )
        )
        if not queued_children:
            return
        child_ids = [child.task_id for child in queued_children]
        unmerged_dep_child_ids = set(
            session.scalars(
                select(TaskDependency.task_id)
                .join(Task, Task.task_id == TaskDependency.depends_on_task_id)
                .where(
                    TaskDependency.task_id.in_(child_ids),
                    Task.status != WorkflowStatus.MERGED.value,
                )
                .distinct()
            )
        )
        for child in queued_children:
            if child.task_id in unmerged_dep_child_ids:
                continue
            child.base_sha = merge_commit_sha
            child.status = WorkflowStatus.READY
            child.updated_at = now
            session.add(
                TaskEvent(
                    task_id=child.task_id,
                    previous_status=WorkflowStatus.QUEUED,
                    next_status=WorkflowStatus.READY,
                    action="TASK_PROMOTED_FROM_QUEUED",
                    sha=merge_commit_sha,
                    timestamp=now,
                    metadata_text=encode_task_event_metadata(
                        {
                            "parent_task_id": parent_task_id,
                            "pr_number": pr_number,
                            "source": "github_api",
                        }
                    ),
                )
            )

    def record_pr_closure(
        self,
        target: PrClosureTarget,
        status: WorkflowStatus,
        merge_commit_sha: str | None = None,
    ) -> bool:
        """Lock the task and binding in the standard order; settle once."""
        if status == WorkflowStatus.MERGED:
            if not isinstance(merge_commit_sha, str):
                raise BusinessRuleError(
                    "merge_commit_sha is required when status is MERGED"
                )
            validate_sha(merge_commit_sha)
        session = self._session
        task, binding = self._locked_pr_binding(target)
        if task is None or binding is None:
            return False
        if task.status in {WorkflowStatus.MERGED, WorkflowStatus.CANCELLED}:
            return True
        if task.status not in {
            WorkflowStatus.READY_IN_REVIEW,
            WorkflowStatus.IN_REVIEW,
            WorkflowStatus.CHANGES_REQUESTED,
            WorkflowStatus.APPROVED,
            WorkflowStatus.ESCALATED,
        }:
            return False
        now = time.time()
        session.add(
            TaskEvent(
                task_id=task.task_id,
                previous_status=task.status,
                next_status=status,
                action="PR_MERGED"
                if status == WorkflowStatus.MERGED
                else "PR_CANCELLED",
                sha=target.head_sha,
                timestamp=now,
                metadata_text=encode_task_event_metadata(
                    {"pr_number": target.pr_number, "source": "github_api"}
                ),
            )
        )
        session.execute(
            update(ReviewAttempt)
            .where(
                ReviewAttempt.task_id == task.task_id, ReviewAttempt.status == "ACTIVE"
            )
            .values(status="EXPIRED")
        )
        task.status = status
        task.updated_at = now
        if status == WorkflowStatus.MERGED:
            assert merge_commit_sha is not None
            session.flush()
            self._promote_queued_children(
                task.task_id, target.pr_number, merge_commit_sha, now
            )
        return True


class SqlAlchemyCiAcknowledgmentRepository:
    """Own one short transaction for a known signed delivery's settlement."""

    def __init__(self, session_scope: SessionScope) -> None:
        self._session_scope = session_scope

    def mark_processed(self, delivery_id: str) -> bool:
        """Lock the inbox row and idempotently settle it before returning."""
        try:
            with self._session_scope() as session:
                with session.begin() as transaction:
                    transaction_options.set_repository_transaction_options(
                        session.connection(), read_only=False
                    )
                    known = session.scalar(
                        select(WebhookInboxRow.delivery_id)
                        .where(WebhookInboxRow.delivery_id == delivery_id)
                        .with_for_update(read=True, key_share=True)
                    )
                    if known is None:
                        transaction.rollback()
                        return False
                    processed = CIProcessedDelivery.__table__
                    session.execute(
                        insert(processed)
                        .values(delivery_id=delivery_id)
                        .on_conflict_do_nothing(
                            index_elements=[processed.c.delivery_id]
                        )
                    )
            return True
        except SQLAlchemyError:
            raise PersistenceUnavailableError(_OPERATION_ERROR) from None
