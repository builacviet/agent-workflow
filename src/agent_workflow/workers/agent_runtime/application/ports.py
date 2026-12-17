"""Layer: Application
Responsibility: Declare the injected agent and review executor ports.
Dependencies: Neutral wire DTOs and typing.
"""

from typing import Any, Protocol

from agent_workflow.contracts.agent_runtime import (
    ExecuteAgentRequest,
    ExecuteAgentResponse,
)


class IAgentExecutor(Protocol):
    def execute(self, request: ExecuteAgentRequest) -> ExecuteAgentResponse: ...


class IReviewExecutor(Protocol):
    def execute_review(self, request: ExecuteAgentRequest, bundle_path: Any) -> str: ...
