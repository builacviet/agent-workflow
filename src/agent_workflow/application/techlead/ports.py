"""Layer: Application
Responsibility: Define Tech Lead outbound capability contracts.
Dependencies: Standard library and Tech Lead application contracts.
"""

from typing import Protocol

from agent_workflow.application.techlead.dtos import (
    ApprovalSnapshot,
    BacklogTaskRef,
    BacklogTaskState,
    ContractBlock,
    DispatchOutcome,
    GitHubIdentity,
    GitHubPullRequest,
    GitHubReview,
    NotionComment,
    NotionIdentity,
    NotionTask,
    TaskFields,
)
from agent_workflow.application.techlead.types import ReviewEvent


class ITechLeadGitHub(Protocol):
    async def identity(self) -> GitHubIdentity: ...
    async def get_pr(self, pr_number: int) -> GitHubPullRequest: ...
    async def submit_review(
        self, pr_number: int, expected_head_sha: str, event: ReviewEvent, body: str
    ) -> GitHubReview: ...


class ITechLeadNotion(Protocol):
    async def identity(self) -> NotionIdentity: ...
    async def get_task(self, page_id: str) -> NotionTask: ...
    async def comment(self, page_id: str, body: str) -> NotionComment: ...


class ITechLeadBacklog(Protocol):
    """Writes limited to the single configured Notion backlog database."""

    async def find_tasks(self, task_id: str) -> tuple[BacklogTaskRef, ...]: ...
    async def create_task(
        self,
        task_id: str,
        fields: TaskFields,
        owner_gate: str,
        contract: tuple[ContractBlock, ...],
    ) -> BacklogTaskRef: ...
    async def read_task(self, page_id: str) -> BacklogTaskState: ...
    async def update_properties(
        self, page_id: str, fields: TaskFields, owner_gate: str | None
    ) -> None: ...
    async def replace_contract(
        self,
        page_id: str,
        remove: tuple[str, ...],
        contract: tuple[ContractBlock, ...],
    ) -> None: ...


class ICommanderDispatch(Protocol):
    """Fixed LEAN-02 start interface behind a trusted adapter; never a shell."""

    async def start(self, snapshot: ApprovalSnapshot) -> DispatchOutcome: ...


class IDispatchLedger(Protocol):
    """Atomic per-approval attempt record; one attempt per approved pin."""

    def claim(self, key: str) -> DispatchOutcome | None: ...
    def record(self, key: str, outcome: DispatchOutcome) -> None: ...
    def release(self, key: str) -> None: ...


class ITaskGuard(Protocol):
    """Non-blocking per-task mutual exclusion for backlog writes."""

    def acquire(self, task_id: str) -> bool: ...
    def release(self, task_id: str) -> None: ...
