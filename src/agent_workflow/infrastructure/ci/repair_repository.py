"""Layer: Infrastructure
Responsibility: Persist fail-closed CI failure repair transitions on the caller's Session.
Dependencies: SQLAlchemy Session, ORM models, and canonical workflow constants.
"""

from __future__ import annotations

import json

from sqlalchemy.orm import Session

from agent_workflow.domain.states import CiVerdict, WorkflowStatus
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.infrastructure.database.models import CITask, Task, TaskEvent

_MAX_REPAIR_ROUNDS = 2
_REPAIR_REQUESTED_ACTION = "CI_FAILURE_REPAIR_REQUESTED"


class SqlAlchemyCiRepairRepository:
    """Lock Task and CITask and transition READY_IN_REVIEW -> CHANGES_REQUESTED."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def request_repair(
        self,
        *,
        task_id: str,
        pr_number: int,
        head_sha: str,
        repair_round: int,
        failure_summary: str,
        now: float,
    ) -> bool:
        session = self._session
        task = session.get(Task, task_id, with_for_update=True)
        binding = session.get(CITask, task_id, with_for_update=True)
        if task is None or binding is None:
            return False
        if (
            task.repository != REPOSITORY
            or task.status != WorkflowStatus.READY_IN_REVIEW
            or task.current_head_sha != head_sha
            or task.completed_review_rounds >= _MAX_REPAIR_ROUNDS
            or binding.pr_number != pr_number
            or binding.head_sha != head_sha
            or binding.verdict != CiVerdict.FAILURE
            or binding.repair_heads >= _MAX_REPAIR_ROUNDS
        ):
            return False

        task.status = WorkflowStatus.CHANGES_REQUESTED
        task.updated_at = now
        binding.repair_heads += 1
        metadata = json.dumps(
            {
                "failure_summary": failure_summary,
                "head_sha": head_sha,
                "pr_number": pr_number,
                "repair_round": repair_round,
            },
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        session.add(
            TaskEvent(
                task_id=task_id,
                previous_status=WorkflowStatus.READY_IN_REVIEW,
                next_status=WorkflowStatus.CHANGES_REQUESTED,
                action=_REPAIR_REQUESTED_ACTION,
                sha=head_sha,
                timestamp=now,
                metadata_text=metadata,
            )
        )
        session.flush()
        return True

    def block_repair_exhausted(
        self,
        *,
        task_id: str,
        pr_number: int,
        head_sha: str,
        repair_heads: int,
        now: float,
    ) -> bool:
        session = self._session
        task = session.get(Task, task_id, with_for_update=True)
        binding = session.get(CITask, task_id, with_for_update=True)
        if task is None or binding is None:
            return False
        if (
            task.repository != REPOSITORY
            or task.status != WorkflowStatus.READY_IN_REVIEW
            or task.current_head_sha != head_sha
            or binding.pr_number != pr_number
            or binding.head_sha != head_sha
            or binding.verdict != CiVerdict.FAILURE
            or binding.repair_heads < _MAX_REPAIR_ROUNDS
        ):
            return False

        task.status = WorkflowStatus.BLOCKED
        task.updated_at = now
        metadata = json.dumps(
            {
                "head_sha": head_sha,
                "pr_number": pr_number,
                "repair_heads": repair_heads,
                "reason": "CI_REPAIR_LIMIT_EXCEEDED",
            },
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        session.add(
            TaskEvent(
                task_id=task_id,
                previous_status=WorkflowStatus.READY_IN_REVIEW,
                next_status=WorkflowStatus.BLOCKED,
                action="CI_REPAIR_LIMIT_EXCEEDED",
                sha=head_sha,
                timestamp=now,
                metadata_text=metadata,
            )
        )
        session.flush()
        return True
