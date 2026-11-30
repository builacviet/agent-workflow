"""Layer: Application
Responsibility: Execute the get notion task operation.
Dependencies: Standard library and Tech Lead application contracts.
"""

from agent_workflow.application.techlead.dtos import NotionTask
from agent_workflow.application.techlead.ports import ITechLeadNotion
from agent_workflow.application.techlead.validators import validate_page_id


class GetNotionTaskUseCase:
    def __init__(self, notion: ITechLeadNotion) -> None:
        self._notion = notion

    async def execute(self, page_id: str) -> NotionTask:
        return await self._notion.get_task(validate_page_id(page_id))
