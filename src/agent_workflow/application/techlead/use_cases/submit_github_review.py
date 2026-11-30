"""Layer: Application
Responsibility: Execute the submit github review operation.
Dependencies: Standard library and Tech Lead application contracts.
"""

from agent_workflow.application.techlead.dtos import GitHubReview, ReviewCommand
from agent_workflow.application.techlead.ports import ITechLeadGitHub
from agent_workflow.application.techlead.validators import (
    validate_body,
    validate_event,
    validate_pr_number,
    validate_sha,
)


class SubmitGitHubReviewUseCase:
    def __init__(self, github: ITechLeadGitHub) -> None:
        self._github = github

    async def execute(self, command: ReviewCommand) -> GitHubReview:
        validate_event(command.event)
        validate_pr_number(command.pr_number)
        validate_sha(command.expected_head_sha)
        validate_body(command.body)
        return await self._github.submit_review(
            command.pr_number, command.expected_head_sha, command.event, command.body
        )
