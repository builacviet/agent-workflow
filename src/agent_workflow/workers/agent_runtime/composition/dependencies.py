"""Layer: Composition
Responsibility: Register and construct runtime executors and execute-agent use cases.
Dependencies: Application use case, executor ports and worker-local runtime adapters.
"""

import time
from collections.abc import Callable

from agent_workflow.workers.agent_runtime.application.ports import (
    IAgentExecutor,
    IReviewExecutor,
)
from agent_workflow.workers.agent_runtime.application.use_cases.execute_agent import (
    ExecuteAgent,
)
from agent_workflow.workers.agent_runtime.infrastructure.agy_executor import (
    AgyCliExecutor,
)
from agent_workflow.workers.agent_runtime.infrastructure.codex_executor import (
    CodexCliExecutor,
)
from agent_workflow.workers.agent_runtime.infrastructure.gemini_executor import (
    GeminiCliExecutor,
)

DEFAULT_RUNTIME = "codex"

CODE_EXECUTOR_FACTORIES: dict[str, Callable[[], IAgentExecutor]] = {
    "codex": CodexCliExecutor,
    "gemini": GeminiCliExecutor,
    "agy": AgyCliExecutor,
}

REVIEW_EXECUTOR_FACTORIES: dict[str, Callable[[], IReviewExecutor]] = {
    "codex": CodexCliExecutor,
    "gemini": GeminiCliExecutor,
    "agy": AgyCliExecutor,
}


def get_code_executor_factory(
    runtime: str | None = None,
) -> Callable[[], IAgentExecutor]:
    selected = DEFAULT_RUNTIME if runtime is None else runtime
    return CODE_EXECUTOR_FACTORIES[selected]


def get_review_executor_factory(
    runtime: str,
) -> Callable[[], IReviewExecutor]:
    return REVIEW_EXECUTOR_FACTORIES[runtime]


def create_codex_execute_agent() -> ExecuteAgent:
    return ExecuteAgent(CodexCliExecutor(), time.time)


def create_codex_executor() -> IReviewExecutor:
    return CodexCliExecutor()


def create_gemini_execute_agent() -> ExecuteAgent:
    return ExecuteAgent(GeminiCliExecutor(), time.time)


def create_gemini_executor() -> IReviewExecutor:
    return GeminiCliExecutor()


def create_agy_execute_agent() -> ExecuteAgent:
    return ExecuteAgent(AgyCliExecutor(), time.time)


def create_agy_executor() -> IReviewExecutor:
    return AgyCliExecutor()


def create_execute_agent(
    executor: IAgentExecutor | None = None,
    *,
    clock: Callable[[], float] | None = None,
) -> ExecuteAgent:
    return ExecuteAgent(executor, time.time if clock is None else clock)
