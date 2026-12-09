"""Layer: Infrastructure
Responsibility: Publish committed Tech Lead reviews to GitHub PRs using host-side App keys.
Dependencies: AppConfig, Application review/techlead contracts, and TechLeadGitHub client.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from agent_workflow.app_config import TechLeadGitHubConfig
from agent_workflow.application.review.publisher import (
    ReviewPublishRequest,
    ReviewPublishResult,
    format_review_markdown,
    idempotency_marker,
    map_verdict_to_github_event,
)
from agent_workflow.application.techlead.dtos import ReviewCommand
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.types import GitHubRepository, ReviewEvent
from agent_workflow.application.techlead.validators import (
    validate_body,
    validate_github_repository,
    validate_pr_number,
    validate_sha,
)
from agent_workflow.infrastructure.techlead.github import TechLeadGitHub, positive_id

GitHubClientFactory = Callable[[TechLeadGitHubConfig, GitHubRepository], TechLeadGitHub]


class TrustedGitHubReviewPublisher:
    """Trusted host-side GitHub PR review publisher backed by TechLeadGitHub."""

    def __init__(
        self,
        config: TechLeadGitHubConfig,
        *,
        client_factory: GitHubClientFactory | None = None,
    ) -> None:
        self._config = config
        self._client_factory: GitHubClientFactory = (
            client_factory
            if client_factory is not None
            else lambda cfg, repo: TechLeadGitHub(cfg, repo)
        )

    def publish(self, request: ReviewPublishRequest) -> ReviewPublishResult:
        try:
            repository = validate_github_repository(request.repository)
        except ValueError:
            raise TechLeadError("Invalid Tech Lead GitHub repository") from None
        validate_pr_number(request.pr_number)
        validate_sha(request.reviewed_head_sha)
        event = map_verdict_to_github_event(request.verdict)
        body = format_review_markdown(request)
        validate_body(body)
        marker = idempotency_marker(
            request.task_id, request.review_round, request.reviewed_head_sha
        )
        return asyncio.run(
            self._publish_async(
                repository=repository,
                request=request,
                event=event,
                body=body,
                marker=marker,
            )
        )

    async def _publish_async(
        self,
        *,
        repository: GitHubRepository,
        request: ReviewPublishRequest,
        event: ReviewEvent,
        body: str,
        marker: str,
    ) -> ReviewPublishResult:
        client = self._client_factory(self._config, repository)
        pr = await client.get_pr(request.pr_number)
        if pr.state != "open" or pr.head_sha != request.reviewed_head_sha:
            raise TechLeadError(
                "GitHub pull request is closed or its HEAD does not match reviewed_head_sha"
            )

        existing_reviews = await client.list_reviews(request.pr_number)
        for existing in existing_reviews:
            user = existing.get("user")
            if (
                isinstance(user, dict)
                and user.get("login") == self._config.bot_login
                and existing.get("commit_id") == request.reviewed_head_sha
                and isinstance(existing.get("body"), str)
                and marker in existing["body"]
            ):
                raw_id = existing.get("id")
                review_id = raw_id if positive_id(raw_id) else None
                raw_url = existing.get("html_url")
                if isinstance(raw_url, str) and raw_url.strip():
                    html_url: str | None = raw_url
                elif review_id is not None:
                    html_url = f"{pr.url}#pullrequestreview-{review_id}"
                else:
                    html_url = None
                raw_state = existing.get("state")
                state = raw_state if isinstance(raw_state, str) else None
                return ReviewPublishResult(
                    published=False,
                    duplicate=True,
                    review_id=review_id,
                    html_url=html_url,
                    state=state,
                )

        command = ReviewCommand(
            pr_number=request.pr_number,
            expected_head_sha=request.reviewed_head_sha,
            event=event,
            body=body,
        )
        submitted = await client.submit_review(
            command.pr_number,
            command.expected_head_sha,
            command.event,
            command.body,
        )
        return ReviewPublishResult(
            published=True,
            duplicate=False,
            review_id=submitted.id,
            html_url=submitted.url,
            state=submitted.state,
        )
