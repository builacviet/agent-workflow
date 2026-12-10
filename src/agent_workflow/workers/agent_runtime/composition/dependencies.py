"""Layer: Composition
Responsibility: Construct the use case with explicitly supplied dependencies.
Dependencies: Application use case, executor port and worker-local Codex adapter.
"""

import time
from collections.abc import Callable

from agent_workflow.workers.agent_runtime.application.ports import IAgentExecutor
from agent_workflow.workers.agent_runtime.application.use_cases.execute_agent import (
    ExecuteAgent,
)
from agent_workflow.workers.agent_runtime.infrastructure.codex_executor import (
    CodexCliExecutor,
)
from agent_workflow.workers.agent_runtime.infrastructure.gemini_executor import (
    GeminiCliExecutor,
)


def create_codex_execute_agent() -> ExecuteAgent:
    return ExecuteAgent(CodexCliExecutor(), time.time)


def create_gemini_execute_agent() -> ExecuteAgent:
    return ExecuteAgent(GeminiCliExecutor(), time.time)


def create_gemini_executor() -> GeminiCliExecutor:
    return GeminiCliExecutor()


def create_execute_agent(
    executor: IAgentExecutor | None = None,
    *,
    clock: Callable[[], float] = time.time,
) -> ExecuteAgent:
    return ExecuteAgent(executor, clock)
