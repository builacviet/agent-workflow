import asyncio
from unittest.mock import AsyncMock

from agent_workflow.application.techlead.dtos import NotionIdentity
from agent_workflow.application.techlead.use_cases.verify_notion_identity import (
    VerifyNotionIdentityUseCase,
)


def test_identity_returns_projection():
    port = AsyncMock()
    port.identity.return_value = NotionIdentity(
        "418f9201-4abd-814f-bb4a-f8e2e7d135bf", "bot"
    )
    assert (
        asyncio.run(VerifyNotionIdentityUseCase(port).execute())
        == port.identity.return_value
    )
    port.identity.assert_awaited_once_with()
