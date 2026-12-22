"""Layer: Application
Responsibility: Record CI evidence, settle PR closure and promote ready queued work atomically.
Dependencies: CI write scope port and domain evidence policy.
"""

from agent_workflow.application.ci.ports import CiWriteScope
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.domain.ci_evidence import (
    CiEvidence,
    PrClosureTarget,
    validate_evidence,
)
from agent_workflow.domain.exceptions import DomainError
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.workflow_identity import validate_sha


class RecordCiEvidenceUseCase:
    def __init__(self, scope: CiWriteScope) -> None:
        self._scope = scope

    def execute(self, evidence: CiEvidence) -> None:
        validate_evidence(evidence)
        try:
            validate_sha(evidence.expected_head_sha)
        except DomainError:
            raise InvalidApplicationRequestError("invalid CI evidence HEAD") from None
        if type(evidence.pr_number) is not int or evidence.pr_number < 1:
            raise InvalidApplicationRequestError("invalid CI evidence PR")
        with self._scope() as (uow, repository), uow:
            state = repository.load_for_record(evidence.task_id)
            verdict = state.verdict_for(evidence)
            repository.record(evidence, verdict)
            uow.commit()

    def has_ready_queued_task(self) -> bool:
        """Preflight without keeping a DB transaction open during GitHub IO."""
        with self._scope() as (uow, repository), uow:
            return repository.has_ready_queued_task()

    def promote_ready_queued_task(self, main_head_sha: str) -> str | None:
        validate_sha(main_head_sha)
        with self._scope() as (uow, repository), uow:
            task_id = repository.promote_ready_queued_task(main_head_sha)
            if task_id is not None:
                uow.commit()
            return task_id

    @staticmethod
    def _validate_pr_target(target: PrClosureTarget) -> None:
        if (
            type(target) is not PrClosureTarget
            or not isinstance(target.task_id, str)
            or not target.task_id.strip()
            or type(target.pr_number) is not int
            or target.pr_number <= 0
            or not isinstance(target.branch, str)
            or not target.branch.strip()
        ):
            raise InvalidApplicationRequestError("invalid PR closure")
        try:
            validate_sha(target.head_sha)
        except DomainError:
            raise InvalidApplicationRequestError("invalid PR closure HEAD") from None

    def record_pr_open(self, target: PrClosureTarget) -> bool:
        """Persist the latest successful open-PR observation for bounded polling."""
        self._validate_pr_target(target)
        with self._scope() as (uow, repository), uow:
            recorded = repository.record_pr_open(target)
            if recorded:
                uow.commit()
            return recorded

    def record_pr_closure(
        self,
        target: PrClosureTarget,
        status: WorkflowStatus,
        merge_commit_sha: str | None = None,
    ) -> bool:
        """Commit an API-confirmed terminal transition, if its binding is current."""
        self._validate_pr_target(target)
        if type(status) is not WorkflowStatus or status not in {
            WorkflowStatus.MERGED,
            WorkflowStatus.CANCELLED,
        }:
            raise InvalidApplicationRequestError("invalid PR closure")
        if status == WorkflowStatus.MERGED:
            if not isinstance(merge_commit_sha, str):
                raise InvalidApplicationRequestError("invalid PR merge_commit_sha")
            try:
                validate_sha(merge_commit_sha)
            except DomainError:
                raise InvalidApplicationRequestError(
                    "invalid PR merge_commit_sha"
                ) from None
        elif merge_commit_sha is not None:
            raise InvalidApplicationRequestError(
                "cancelled PR closure must not supply merge_commit_sha"
            )
        with self._scope() as (uow, repository), uow:
            recorded = repository.record_pr_closure(
                target, status, merge_commit_sha=merge_commit_sha
            )
            if recorded:
                uow.commit()
            return recorded
