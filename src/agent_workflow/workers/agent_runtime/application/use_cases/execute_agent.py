"""Layer: Application
Responsibility: Validate and execute one agent request with deadline and receipt checks.
Dependencies: Wire DTOs, canonical errors and injected executor and clock.
"""

import logging
import math
import time
from collections.abc import Callable

from agent_workflow.application.exceptions import (
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.contracts.agent_runtime import (
    ExecuteAgentRequest,
    ExecuteAgentResponse,
)
from agent_workflow.workers.agent_runtime.application.executor_helpers import (
    SafeRuntimeExecutionError,
    sanitize_diagnostic,
)
from agent_workflow.workers.agent_runtime.application.ports import IAgentExecutor

_LOGGER = logging.getLogger(__name__)


class ExecuteAgent:
    def __init__(
        self,
        executor: IAgentExecutor | None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._executor = executor
        self._clock = time.time if clock is None else clock

    def _check_deadline(self, deadline: float) -> None:
        now = self._clock()
        if type(now) not in (int, float) or not math.isfinite(now) or now >= deadline:
            raise RuntimeExecutionError("agent deadline exceeded")

    def execute(self, request: ExecuteAgentRequest) -> ExecuteAgentResponse:
        try:
            if type(request) is not ExecuteAgentRequest:
                raise ValueError("invalid request type")
            request.validate()
        except ValueError:
            raise RuntimeContractError("invalid agent request") from None
        try:
            self._check_deadline(request.deadline)
            if self._executor is None:
                raise RuntimeExecutionError("agent executor not configured")
            response = self._executor.execute(request)
            self._check_deadline(request.deadline)
        except SafeRuntimeExecutionError:
            raise
        except Exception as exc:
            _LOGGER.error(
                "agent_execution_failed dispatch_id=%s runtime=%s role=%s error_type=%s detail=%s",
                request.dispatch_id,
                request.spec.runtime,
                request.role,
                type(exc).__name__,
                sanitize_diagnostic(str(exc)),
                extra={
                    "event": "agent_execution_failed",
                    "dispatch_id": request.dispatch_id,
                    "runtime": request.spec.runtime,
                    "phase": request.role,
                    "error_type": type(exc).__name__,
                },
            )
            raise RuntimeExecutionError("agent execution failed") from None
        try:
            if type(response) is not ExecuteAgentResponse:
                raise ValueError("invalid response type")
            response.validate()
            if (
                response.version != request.version
                or response.dispatch_id != request.dispatch_id
                or response.input_sha != request.input_sha
                or response.spec != request.spec
            ):
                raise ValueError("invalid response provenance")
        except ValueError:
            raise RuntimeContractError("invalid agent response") from None
        if response.exit_code != 0:
            raise RuntimeExecutionError("agent execution failed")
        return response
