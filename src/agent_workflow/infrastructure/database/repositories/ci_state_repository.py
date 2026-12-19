"""Layer: Infrastructure
Responsibility: Persist CI binding, observations and inbox acknowledgments.
Dependencies: SQLAlchemy Session and domain CI snapshots.
"""

import json
import time
from collections.abc import Callable
from contextlib import AbstractContextManager

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from agent_workflow.application.exceptions import PersistenceUnavailableError
from agent_workflow.domain.ci_evidence import CiEvidence, PrClosureTarget
from agent_workflow.domain.ci_tracking import CiRecordSnapshot, CiTrackingSnapshot
from agent_workflow.domain.states import CiVerdict, WorkflowStatus
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.infrastructure.database import transaction_options
from agent_workflow.infrastructure.database.models import (
    CIObservation,
    CIProcessedDelivery,
    CITask,
    ReviewAttempt,
    Task,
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

    def record_pr_closure(
        self, target: PrClosureTarget, status: WorkflowStatus
    ) -> bool:
        """Lock the task and binding in the standard order; settle once."""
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
                metadata_text=json.dumps(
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
