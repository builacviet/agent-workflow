"""Layer: Application
Responsibility: Declare the injected agent executor port.
Dependencies: Neutral wire DTOs and typing.
"""

from typing import Protocol

from agent_workflow.contracts.agent_runtime import (
    ExecuteAgentRequest,
    ExecuteAgentResponse,
)


class IAgentExecutor(Protocol):
    def execute(self, request: ExecuteAgentRequest) -> ExecuteAgentResponse: ...
