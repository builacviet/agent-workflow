"""Layer: Infrastructure
Responsibility: Execute the fixed device-auth Codex CLI inside the worker workspace.
Dependencies: Neutral wire DTOs, canonical errors and standard-library process/filesystem I/O.
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import NoReturn

from agent_workflow.application.exceptions import RuntimeExecutionError
from agent_workflow.contracts.agent_runtime import (
    ExecuteAgentRequest,
    ExecuteAgentResponse,
)

_MAX_STDERR_CHARS = 500
_SECRET_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{8,}\b"), "[REDACTED]"),
    (
        re.compile(r"(?i)((?:api[_-]?key|token|secret|password)\s*[=:]\s*)[^\s,;\"']+"),
        r"\1[REDACTED]",
    ),
)


def _sanitize_stderr(raw: object) -> str:
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    elif isinstance(raw, str):
        text = raw
    else:
        return ""
    cleaned = " ".join(text.split())
    if not cleaned:
        return ""
    for pattern, replacement in _SECRET_REPLACEMENTS:
        cleaned = pattern.sub(replacement, cleaned)
    if len(cleaned) > _MAX_STDERR_CHARS:
        cleaned = "..." + cleaned[-(_MAX_STDERR_CHARS - 3) :]
    return cleaned


def _fail(reason: str) -> NoReturn:
    message = f"Codex execution failed: {reason}"
    print(message, file=sys.stderr, flush=True)
    raise RuntimeExecutionError(message) from None


class CodexCliExecutor:
    # Declared package version from docker/agent-runtime.Dockerfile; never observed telemetry.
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
            try:
                home, codex_home = Path(env["HOME"]), Path(env["CODEX_HOME"])
            except KeyError:
                _fail("missing HOME or CODEX_HOME")
            auth = codex_home / "auth.json"
            if auth.is_symlink() or not auth.is_file():
                _fail("missing device login")
            try:
                runtime_limit = int(env.get("WFC_RUNTIME_SECONDS", "1800"))
            except ValueError:
                _fail("invalid WFC_RUNTIME_SECONDS")
            timeout = min(request.deadline - time.time(), runtime_limit)
            if timeout <= 0:
                _fail("expired deadline")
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
                    "--dangerously-bypass-approvals-and-sandbox",
                    "--model",
                    request.spec.model,
                    "-",
                ],
                input=request.prompt,
                text=True,
                env=env,
                cwd="/workspace",
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
            )
            returncode = result.returncode
            if type(returncode) is not int or returncode != 0:
                snippet = _sanitize_stderr(getattr(result, "stderr", None))
                if type(returncode) is not int:
                    reason = f"invalid returncode ({type(returncode).__name__})"
                else:
                    reason = f"exit code {returncode}"
                if snippet:
                    reason = f"{reason} (stderr: {snippet})"
                _fail(reason)
        except RuntimeExecutionError:
            raise
        except subprocess.TimeoutExpired as exc:
            snippet = _sanitize_stderr(getattr(exc, "stderr", None))
            reason = f"timed out after {exc.timeout}s"
            if snippet:
                reason = f"{reason} (stderr: {snippet})"
            _fail(reason)
        except Exception as exc:
            _fail(f"unexpected {type(exc).__name__}")
        return ExecuteAgentResponse(
            request.version,
            request.dispatch_id,
            request.input_sha,
            request.spec,
            self.declared_runtime_version,
            0,
        )
