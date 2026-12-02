"""Layer: Infrastructure
Responsibility: Execute the fixed device-auth Codex CLI inside the worker workspace.
Dependencies: Neutral wire DTOs, canonical errors and standard-library process/filesystem I/O.
"""

import os
import subprocess
import time
from pathlib import Path

from agent_workflow.application.exceptions import RuntimeExecutionError
from agent_workflow.contracts.agent_runtime import (
    ExecuteAgentRequest,
    ExecuteAgentResponse,
)


class CodexCliExecutor:
    # Declared package version from docker/coder.Dockerfile; never observed telemetry.
    declared_runtime_version = "0.161.0"

    def execute(self, request: ExecuteAgentRequest) -> ExecuteAgentResponse:
        request.validate()
        if (
            request.spec.runtime != "codex"
            or request.spec.provider != "openai"
            or request.spec.effort is not None
        ):
            raise RuntimeExecutionError("unsupported Codex selection")
        env = dict(os.environ)
        env.pop("CODEX_API_KEY", None)
        env.pop("OPENAI_API_KEY", None)
        if env.get("WFC_CODEX_MODEL") != request.spec.model:
            raise RuntimeExecutionError("Codex model differs from admitted plan")
        try:
            home, codex_home = Path(env["HOME"]), Path(env["CODEX_HOME"])
            auth = codex_home / "auth.json"
            if auth.is_symlink() or not auth.is_file():
                raise ValueError("missing device login")
            timeout = min(
                request.deadline - time.time(),
                int(env.get("WFC_RUNTIME_SECONDS", "1800")),
                1800,
            )
            if timeout <= 0:
                raise ValueError("expired deadline")
            home.mkdir(parents=True, exist_ok=True)
            codex_home.mkdir(parents=True, exist_ok=True)
            result = subprocess.run(
                [
                    "codex",
                    "exec",
                    "-c",
                    'cli_auth_credentials_store="file"',
                    "--ephemeral",
                    "--ignore-user-config",
                    "--ignore-rules",
                    "--skip-git-repo-check",
                    "--sandbox",
                    "workspace-write",
                    "--model",
                    request.spec.model,
                    "-",
                ],
                input=request.prompt,
                text=True,
                env=env,
                cwd="/workspace",
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
            if type(result.returncode) is not int or result.returncode != 0:
                raise ValueError("Codex failed")
        except Exception:
            raise RuntimeExecutionError("Codex execution failed") from None
        return ExecuteAgentResponse(
            request.version,
            request.dispatch_id,
            request.input_sha,
            request.spec,
            self.declared_runtime_version,
            0,
        )
