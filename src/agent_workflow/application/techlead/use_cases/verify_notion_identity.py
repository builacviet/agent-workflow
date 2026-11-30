"""Layer: Application
Responsibility: Execute the verify notion identity operation.
Dependencies: Standard library and Tech Lead application contracts.
"""

from agent_workflow.application.techlead.dtos import NotionIdentity
from agent_workflow.application.techlead.ports import ITechLeadNotion


class VerifyNotionIdentityUseCase:
    def __init__(self, port: ITechLeadNotion) -> None:
        self.port = port

    async def execute(self) -> NotionIdentity:
        return await self.port.identity()
