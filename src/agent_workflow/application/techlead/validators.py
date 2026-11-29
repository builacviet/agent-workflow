"""Layer: Application
Responsibility: Validate Tech Lead integration inputs.
Dependencies: Tech Lead application contracts.
"""

from agent_workflow.application.techlead.ports import GitHubRepository


def validate_github_repository(repository: str) -> GitHubRepository:
    if repository == "builacviet/agent-workflow":
        return "builacviet/agent-workflow"
    if repository == "builacviet/agent-dev-commander":
        return "builacviet/agent-dev-commander"
    raise ValueError("Invalid Tech Lead GitHub repository")
