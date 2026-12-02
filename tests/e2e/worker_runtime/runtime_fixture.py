"""Test-only executor port; never copied by a production Dockerfile."""

import json
import sys
import time
from dataclasses import replace
from pathlib import Path

from agent_workflow.contracts.agent_runtime import ExecuteAgentResponse
from agent_workflow.workers.agent_runtime.application.use_cases.execute_agent import (
    ExecuteAgent,
)
from agent_workflow.workers.agent_runtime.interfaces.cli import main as fixed_main
from agent_workflow.workers.agent_runtime.interfaces.main import main


class FixtureExecutor:
    def execute(self, request):
        context = json.loads(request.prompt.split("\n", 1)[1])
        case = context["description"]
        if case == "timeout":
            time.sleep(90)
        if case == "failed-code":
            raise RuntimeError("synthetic code failure")
        Path("answer.py").write_text(
            "ANSWER = " + ("0" if case == "failed-test" else "42") + "\n"
        )
        response = ExecuteAgentResponse(
            request.version,
            request.dispatch_id,
            request.input_sha,
            request.spec,
            "0.161.0",
            0,
        )
        # Deliberately corrupt at the external port, preserving ExecuteAgent checks.
        if case == "mismatched-result":
            response = replace(response, dispatch_id="0" * 32)
        if case == "stale-result":
            response = replace(response, input_sha="0" * 40)
        return response


if __name__ == "__main__":
    from deny_network import deny_network

    deny_network()
    if sys.argv[1:] == ["code"]:
        raise SystemExit(main(use_case=ExecuteAgent(FixtureExecutor())))
    raise SystemExit(fixed_main())
