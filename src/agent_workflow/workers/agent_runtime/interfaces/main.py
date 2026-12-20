"""Layer: Interfaces/CLI
Responsibility: Read one request, invoke the injected use case and write one response.
Dependencies: Wire schemas, Application and explicit Composition factory.
"""

import logging
import sys
from contextlib import redirect_stderr, redirect_stdout
from typing import TextIO

from agent_workflow.application.exceptions import RuntimeExecutionError
from agent_workflow.workers.agent_runtime.application.executor_helpers import (
    SafeRuntimeExecutionError,
    sanitize_diagnostic,
)
from agent_workflow.workers.agent_runtime.application.use_cases.execute_agent import (
    ExecuteAgent,
)
from agent_workflow.workers.agent_runtime.composition.dependencies import (
    create_execute_agent,
)
from agent_workflow.workers.agent_runtime.interfaces.schemas import (
    MAX_REQUEST_CHARS,
    decode_request,
    encode_response,
)

_LOGGER = logging.getLogger(__name__)


class _Discard:
    """Discard incidental Python output without accumulating provider logs."""

    def write(self, value: str) -> int:
        return len(value)

    def flush(self) -> None:
        pass


def main(
    *,
    use_case: ExecuteAgent | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    source = sys.stdin if stdin is None else stdin
    output = sys.stdout if stdout is None else stdout
    errors = sys.stderr if stderr is None else stderr
    try:
        # Provider output must never corrupt the wire receipt or expose prompt text.
        with redirect_stdout(_Discard()), redirect_stderr(_Discard()):
            request = decode_request(source.read(MAX_REQUEST_CHARS + 1))
            app = create_execute_agent() if use_case is None else use_case
            response = app.execute(request)
            payload = encode_response(response)
        output.write(payload + "\n")
    except SafeRuntimeExecutionError as exc:
        diagnostic = sanitize_diagnostic(exc.safe_message)
        errors.write(f"{diagnostic or 'agent runtime failed'}\n")
        return 1
    except RuntimeExecutionError as exc:
        _LOGGER.error(
            "agent_runtime_failed phase=code error_type=%s detail=%s",
            type(exc).__name__,
            sanitize_diagnostic(str(exc)),
            extra={
                "event": "agent_runtime_failed",
                "phase": "code",
                "error_type": type(exc).__name__,
            },
        )
        errors.write("agent runtime failed\n")
        return 1
    except Exception as exc:
        _LOGGER.error(
            "agent_runtime_failed phase=code error_type=%s detail=%s",
            type(exc).__name__,
            sanitize_diagnostic(str(exc)),
            extra={
                "event": "agent_runtime_failed",
                "phase": "code",
                "error_type": type(exc).__name__,
            },
        )
        errors.write("agent runtime failed\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
