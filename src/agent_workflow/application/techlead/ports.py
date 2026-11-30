"""Layer: Application
Responsibility: Define Tech Lead outbound capability contracts.
Dependencies: Standard library and Tech Lead application contracts.
"""

from typing import Protocol

from agent_workflow.application.techlead.dtos import (
    GitHubIdentity,
    GitHubPullRequest,
    GitHubReview,
    NotionComment,
    NotionIdentity,
    NotionTask,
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
