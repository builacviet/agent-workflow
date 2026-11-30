import asyncio
from unittest.mock import AsyncMock

import pytest

from agent_workflow.application.techlead.dtos import GitHubReview, ReviewCommand
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.use_cases.submit_github_review import (
    SubmitGitHubReviewUseCase,
)

SHA = "a" * 40


@pytest.mark.parametrize("event", ["COMMENT", "APPROVE", "REQUEST_CHANGES"])
def test_submit_review(event):
    port = AsyncMock()
    port.submit_review.return_value = GitHubReview(1, SHA, "bot", "url", "state")
    assert (
        asyncio.run(
            SubmitGitHubReviewUseCase(port).execute(
                ReviewCommand(42, SHA, event, "body")
            )
        )
        == port.submit_review.return_value
    )
    port.submit_review.assert_awaited_once_with(42, SHA, event, "body")


@pytest.mark.parametrize(
    "command",
    [
        ReviewCommand(0, SHA, "COMMENT", "x"),
        ReviewCommand(True, SHA, "COMMENT", "x"),
        ReviewCommand(1, "bad", "COMMENT", "x"),
        ReviewCommand(1, SHA, "BAD", "x"),
        ReviewCommand(1, SHA, "COMMENT", " "),
    ],
)
def test_invalid_review_never_calls_port(command):
    port = AsyncMock()
    with pytest.raises(TechLeadError):
        asyncio.run(SubmitGitHubReviewUseCase(port).execute(command))
    port.submit_review.assert_not_awaited()
