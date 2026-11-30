"""Layer: Application
Responsibility: Execute the get github pr operation.
Dependencies: Standard library and Tech Lead application contracts.
"""

from agent_workflow.application.techlead.dtos import GitHubPullRequest
from agent_workflow.application.techlead.ports import ITechLeadGitHub
from agent_workflow.application.techlead.validators import validate_pr_number


class GetGitHubPRUseCase:
    def __init__(self, github: ITechLeadGitHub) -> None:
        self._github = github

    async def execute(self, pr_number: int) -> GitHubPullRequest:
        validate_pr_number(pr_number)
        return await self._github.get_pr(pr_number)
