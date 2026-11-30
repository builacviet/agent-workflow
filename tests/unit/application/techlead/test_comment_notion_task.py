import asyncio
from unittest.mock import AsyncMock

import pytest

from agent_workflow.application.techlead.dtos import NotionComment, NotionCommentCommand
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.use_cases.comment_notion_task import (
    CommentNotionTaskUseCase,
)

PAGE = "418f9201-4abd-814f-bb4a-f8e2e7d135bf"


def test_comment_returns_projection():
    port = AsyncMock()
    port.comment.return_value = NotionComment(PAGE, PAGE, PAGE)
    assert (
        asyncio.run(
            CommentNotionTaskUseCase(port).execute(NotionCommentCommand(PAGE, "body"))
        )
        == port.comment.return_value
    )
    port.comment.assert_awaited_once_with(PAGE, "body")


@pytest.mark.parametrize("page,body", [("invalid", "body"), (PAGE, ""), (PAGE, "\x00")])
def test_invalid_comment_never_calls_port(page, body):
    port = AsyncMock()
    with pytest.raises(TechLeadError):
        asyncio.run(
            CommentNotionTaskUseCase(port).execute(NotionCommentCommand(page, body))
        )
    port.comment.assert_not_awaited()
