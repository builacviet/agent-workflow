import asyncio
from unittest.mock import AsyncMock

import pytest

from agent_workflow.application.techlead.dtos import GitHubPullRequest
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.use_cases.get_github_pr import (
    GetGitHubPRUseCase,
)


def test_get_pr_returns_projection():
    port = AsyncMock()
    port.get_pr.return_value = GitHubPullRequest(
        "builacviet/agent-workflow", 42, "a" * 40, "open", False, "url"
    )
    assert asyncio.run(GetGitHubPRUseCase(port).execute(42)) == port.get_pr.return_value
    port.get_pr.assert_awaited_once_with(42)


def test_invalid_pr_never_calls_port():
    port = AsyncMock()
    with pytest.raises(TechLeadError):
        asyncio.run(GetGitHubPRUseCase(port).execute(0))
    port.get_pr.assert_not_awaited()
