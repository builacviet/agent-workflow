"""Layer: Application
Responsibility: Define immutable Tech Lead command and result contracts.
Dependencies: Standard library and Tech Lead application contracts.
"""

from dataclasses import dataclass

from agent_workflow.application.techlead.types import GitHubRepository, ReviewEvent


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
