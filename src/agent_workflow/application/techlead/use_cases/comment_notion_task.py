"""Layer: Application
Responsibility: Execute the comment notion task operation.
Dependencies: Standard library and Tech Lead application contracts.
"""

from agent_workflow.application.techlead.dtos import NotionComment, NotionCommentCommand
from agent_workflow.application.techlead.ports import ITechLeadNotion
from agent_workflow.application.techlead.validators import (
    validate_body,
    validate_page_id,
)


class CommentNotionTaskUseCase:
    def __init__(self, notion: ITechLeadNotion) -> None:
        self._notion = notion

    async def execute(self, command: NotionCommentCommand) -> NotionComment:
        page_id = validate_page_id(command.page_id)
        validate_body(command.body)
        return await self._notion.comment(page_id, command.body)
