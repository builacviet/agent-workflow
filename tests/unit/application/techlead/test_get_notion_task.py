import asyncio
from unittest.mock import AsyncMock

import pytest

from agent_workflow.application.techlead.dtos import NotionTask
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.use_cases.get_notion_task import (
    GetNotionTaskUseCase,
)

PAGE = "418f9201-4abd-814f-bb4a-f8e2e7d135bf"


def test_get_task_normalizes_page_id():
    port = AsyncMock()
    port.get_task.return_value = NotionTask(PAGE, "title", (), False)
    assert (
        asyncio.run(GetNotionTaskUseCase(port).execute(PAGE.replace("-", "").upper()))
        == port.get_task.return_value
    )
    port.get_task.assert_awaited_once_with(PAGE)


def test_invalid_page_never_calls_port():
    port = AsyncMock()
    with pytest.raises(TechLeadError):
        asyncio.run(GetNotionTaskUseCase(port).execute("invalid"))
    port.get_task.assert_not_awaited()
