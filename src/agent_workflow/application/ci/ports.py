"""Layer: Application
Responsibility: Define CI transaction and trusted read contracts.
Dependencies: Application DTOs and Domain CI snapshots.
"""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import Protocol

from agent_workflow.application.ci.dtos import CiTrackedTaskSnapshot
from agent_workflow.application.shared.unit_of_work import IUnitOfWork
from agent_workflow.domain.ci_evidence import (
    CiEvidence,
    PrClosureTarget,
    WebhookNotification,
)
from agent_workflow.domain.ci_tracking import (
    CiApprovalSnapshot,
    CiRecordSnapshot,
    CiTrackingSnapshot,
)
from agent_workflow.domain.states import WorkflowStatus


class ICiBusinessWriteRepository(Protocol):
    def has_ready_queued_task(self) -> bool: ...

    def promote_ready_queued_task(self, main_head_sha: str) -> str | None: ...

    def load_for_tracking(self, task_id: str) -> CiTrackingSnapshot: ...

    def track(self, task_id: str, pr_number: int, head_sha: str) -> None: ...

    def load_for_record(self, task_id: str) -> CiRecordSnapshot: ...

    def record(self, evidence: CiEvidence, verdict: str) -> None: ...

    def record_pr_closure(
        self,
        target: PrClosureTarget,
        status: WorkflowStatus,
        merge_commit_sha: str | None = None,
    ) -> bool: ...

    def record_pr_open(self, target: PrClosureTarget) -> bool: ...


CiWriteScope = Callable[
    [], AbstractContextManager[tuple[IUnitOfWork, ICiBusinessWriteRepository]]
]


class ICiRepairRepository(Protocol):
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
        """Transition READY_IN_REVIEW -> CHANGES_REQUESTED if repair_heads < 2."""
        ...

    def block_repair_exhausted(
        self,
        *,
        task_id: str,
        pr_number: int,
        head_sha: str,
        repair_heads: int,
        now: float,
    ) -> bool:
        """Transition READY_IN_REVIEW -> BLOCKED when repair_heads >= 2."""
        ...


CiRepairScope = Callable[
    [], AbstractContextManager[tuple[IUnitOfWork, ICiRepairRepository]]
]


class ICiAcknowledgmentRepository(Protocol):
    def mark_processed(self, delivery_id: str) -> bool:
        """Settle a known delivery atomically; return False if it is unknown."""
        ...


class ICiApprovalReader(Protocol):
    def approved(self, task_id: str, head_sha: str) -> CiApprovalSnapshot | None: ...


class ICiReconciliationReader(Protocol):
    """Read projections needed to reconcile pending CI notifications."""

    def tracked(self, limit: int = 32) -> tuple[CiTrackedTaskSnapshot, ...]: ...

    def pr_closure_targets(
        self,
        pr_numbers: tuple[int, ...] | None,
        after_task: str | None = None,
        due_before: float | None = None,
    ) -> tuple[PrClosureTarget, ...]: ...

    def previous_failure(self, task_id: str, head_sha: str) -> bool: ...

    def pending_events(self, limit: int = 20) -> list[WebhookNotification]: ...


class ICiStateReader(ICiApprovalReader, ICiReconciliationReader, Protocol):
    """CI read projections for approval and reconciliation."""


class ICiLeadershipScope(Protocol):
    """Run a single CI pass under a freshly acquired ownership lifetime."""

    def acquired_scope(self) -> AbstractContextManager[None]: ...

    def require_owner(self) -> None: ...


class ICiChecksReader(Protocol):
    """Trusted GitHub Checks transport, including complete pagination."""

    installation_id: int

    def get_main_head_sha(self, repository: str) -> str: ...

    def get_pull_request(self, repository: str, number: int) -> Mapping: ...

    def list_check_runs(self, repository: str, sha: str) -> Mapping: ...
