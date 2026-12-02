"""Layer: Composition
Responsibility: Construct the use case with explicitly supplied dependencies.
Dependencies: Application use case and executor port.
"""

import time
from collections.abc import Callable

from agent_workflow.workers.agent_runtime.application.ports import IAgentExecutor
from agent_workflow.workers.agent_runtime.application.use_cases.execute_agent import (
    ExecuteAgent,
)


def create_execute_agent(
    executor: IAgentExecutor | None = None,
    *,
    clock: Callable[[], float] = time.time,
) -> ExecuteAgent:
    return ExecuteAgent(executor, clock)
