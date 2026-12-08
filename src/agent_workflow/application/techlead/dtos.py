"""Layer: Application
Responsibility: Define immutable Tech Lead command and result contracts.
Dependencies: Standard library and Tech Lead application contracts.
"""

from dataclasses import dataclass

from agent_workflow.application.techlead.types import (
    CodexEffort,
    ContractBlockType,
    DispatchStatus,
    GitHubRepository,
    QcPolicy,
    ReviewEvent,
    TaskMilestone,
    TaskPriority,
    TaskStatus,
)


@dataclass(frozen=True)
class GitHubIdentity:
    app_id: int
    app_slug: str
    installation_id: int
    login: str
    id: int
    type: str


@dataclass(frozen=True)
class GitHubPullRequest:
    repository: GitHubRepository
    number: int
    head_sha: str
    state: str
    draft: bool
    url: str


@dataclass(frozen=True)
class GitHubReview:
    id: int
    commit_id: str
    author: str
    url: str
    state: str


@dataclass(frozen=True)
class ReviewCommand:
    pr_number: int
    expected_head_sha: str
    event: ReviewEvent
    body: str


@dataclass(frozen=True)
class NotionIdentity:
    id: str
    type: str


@dataclass(frozen=True)
class NotionBlock:
    type: str
    text: str


@dataclass(frozen=True)
class NotionTask:
    id: str
    title: str
    blocks: tuple[NotionBlock, ...]
    truncated: bool


@dataclass(frozen=True)
class NotionComment:
    id: str
    page_id: str
    author_id: str


@dataclass(frozen=True)
class NotionCommentCommand:
    page_id: str
    body: str


@dataclass(frozen=True)
class ContractBlock:
    type: ContractBlockType
    text: str


@dataclass(frozen=True)
class TaskFields:
    """Writable backlog properties; None leaves the property unchanged."""

    title: str | None = None
    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    milestone: TaskMilestone | None = None
    qc_policy: QcPolicy | None = None
    depends_on: str | None = None


@dataclass(frozen=True)
class ApprovalCommand:
    """Explicit Owner-approved pin and start intent; never derived from live Notion."""

    approved_revision: str
    base: str
    branch: str
    model: str
    effort: CodexEffort
    network: bool
    repository: GitHubRepository = "builacviet/agent-dev-commander"


@dataclass(frozen=True)
class CreateTaskCommand:
    task_id: str
    fields: TaskFields
    contract: tuple[ContractBlock, ...]
    dispatch: ApprovalCommand | None = None


@dataclass(frozen=True)
class UpdateTaskCommand:
    page_id: str
    task_id: str
    expected_revision: str
    fields: TaskFields = TaskFields()
    contract: tuple[ContractBlock, ...] | None = None
    dispatch: ApprovalCommand | None = None


@dataclass(frozen=True)
class SnapshotCommand:
    page_id: str
    task_id: str
    approval: ApprovalCommand


@dataclass(frozen=True)
class BacklogTaskRef:
    page_id: str
    url: str
    task_id: str


@dataclass(frozen=True)
class BacklogTaskState:
    """Live task page with the complete raw contract block tree."""

    page_id: str
    url: str
    task_id: str
    status: str | None
    owner_gate: str | None
    archived: bool
    blocks: tuple[dict, ...]


@dataclass(frozen=True)
class ApprovedIntent:
    """Wire-compatible with Commander LEAN-01 ``ApprovedIntent``."""

    task: str
    repository: str
    base: str
    branch: str
    model: str
    effort: str
    network: str
    reviewer: str
    operation: str
    session: str | None = None
    prior_invocation: str | None = None


@dataclass(frozen=True)
class ApprovalSnapshot:
    """Wire-compatible with Commander LEAN-01 ``ApprovalSnapshot``."""

    task: str
    page: str
    revision: str
    base: str
    approved_intent: ApprovedIntent
    approved_blocks: tuple[str, ...]


@dataclass(frozen=True)
class DispatchOutcome:
    status: DispatchStatus
    invocation: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class TaskWriteResult:
    task_id: str
    page_id: str
    url: str
    status: str | None
    owner_gate: str | None
    revision: str
    created: bool
    changed: bool
    duplicate: bool
    dispatch: DispatchOutcome | None = None
