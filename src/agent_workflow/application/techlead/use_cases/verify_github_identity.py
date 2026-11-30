"""Layer: Application
Responsibility: Execute the verify github identity operation.
Dependencies: Standard library and Tech Lead application contracts.
"""

from agent_workflow.application.techlead.dtos import GitHubIdentity
from agent_workflow.application.techlead.ports import ITechLeadGitHub


class VerifyGitHubIdentityUseCase:
    def __init__(self, github: ITechLeadGitHub) -> None:
        self._github = github

    async def execute(self) -> GitHubIdentity:
        return await self._github.identity()
