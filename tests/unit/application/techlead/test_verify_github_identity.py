import asyncio
from dataclasses import FrozenInstanceError
from unittest.mock import AsyncMock

import pytest

from agent_workflow.application.techlead.dtos import GitHubIdentity
from agent_workflow.application.techlead.use_cases.verify_github_identity import (
    VerifyGitHubIdentityUseCase,
)


def test_identity_returns_immutable_projection():
    port = AsyncMock()
    port.identity.return_value = GitHubIdentity(1, "app", 2, "bot", 3, "Bot")
    result = asyncio.run(VerifyGitHubIdentityUseCase(port).execute())
    assert result == port.identity.return_value
    port.identity.assert_awaited_once_with()
    with pytest.raises(FrozenInstanceError):
        result.id = 9
