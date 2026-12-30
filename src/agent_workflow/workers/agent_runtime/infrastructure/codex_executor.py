"""Layer: Infrastructure
Responsibility: Execute the fixed device-auth Codex CLI inside the worker workspace.
Dependencies: Neutral wire DTOs, canonical errors and standard-library process/filesystem I/O.
"""

import json
import logging
import os
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NoReturn

from agent_workflow.contracts.agent_runtime import (
    RECEIPT_VERSION,
    ExecuteAgentRequest,
    ExecuteAgentResponse,
)
from agent_workflow.contracts.exceptions import RuntimeExecutionError
from agent_workflow.workers.agent_runtime.application.cli_usage_parser import (
    CliUsageMetrics,
    parse_cli_usage,
)
from agent_workflow.workers.agent_runtime.application.cli_usage_parser import (
    receipt_telemetry as _receipt_telemetry,
)
from agent_workflow.workers.agent_runtime.application.executor_helpers import (
    PLUGIN_EFFORT_ENV,
    PLUGIN_MODEL_ENV,
    build_review_prompt,
    check_cli_subprocess_result,
    fail_cli_execution,
    handle_cli_subprocess_timeout,
)

_LOGGER = logging.getLogger(__name__)

_ALLOWED_EFFORTS: frozenset[str | None] = frozenset(
    (None, "low", "medium", "high", "xhigh")
)


def _fail(
    reason: str,
    *,
    dispatch_id: str | None = None,
    phase: str = "code",
    error_type: str | None = None,
) -> NoReturn:
    fail_cli_execution(
        logger=_LOGGER,
        runtime_label="Codex",
        runtime_name="codex",
        reason=reason,
        dispatch_id=dispatch_id,
        phase=phase,
        error_type=error_type,
    )


class CodexCliExecutor:
    # Declared package version from docker/codex-runtime.Dockerfile; never observed telemetry.
    declared_runtime_version = "0.161.0"

    def __init__(self) -> None:
        self.last_usage: CliUsageMetrics = CliUsageMetrics()

    def execute(self, request: ExecuteAgentRequest) -> ExecuteAgentResponse:
        request.validate()
        if (
            request.spec.runtime != "codex"
            or request.spec.provider != "openai"
            or request.spec.effort not in _ALLOWED_EFFORTS
        ):
            raise RuntimeExecutionError("unsupported Codex selection")
        env = dict(os.environ)
        env.pop("CODEX_API_KEY", None)
        env.pop("OPENAI_API_KEY", None)
        if env.get(PLUGIN_MODEL_ENV) != request.spec.model:
            raise RuntimeExecutionError("Codex model differs from admitted plan")
        if env.get(PLUGIN_EFFORT_ENV) != request.spec.effort:
            raise RuntimeExecutionError("Codex effort differs from admitted plan")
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
            cmd = [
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
            ]
            if request.spec.effort is not None:
                cmd.extend(["-c", f'model_reasoning_effort="{request.spec.effort}"'])
            cmd.append("-")
            started = time.monotonic()
            result = subprocess.run(
                cmd,
                input=request.prompt,
                text=True,
                env=env,
                cwd="/workspace",
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
            )
            check_cli_subprocess_result(
                result,
                logger=_LOGGER,
                runtime_label="Codex",
                runtime_name="codex",
                dispatch_id=request.dispatch_id,
                phase="code",
                duration_ms=(time.monotonic() - started) * 1000,
            )
            self.last_usage = parse_cli_usage(
                "codex",
                stderr=getattr(result, "stderr", None),
            )
        except RuntimeExecutionError:
            raise
        except subprocess.TimeoutExpired as exc:
            handle_cli_subprocess_timeout(
                exc,
                logger=_LOGGER,
                runtime_label="Codex",
                runtime_name="codex",
                dispatch_id=request.dispatch_id,
                phase="code",
                duration_ms=(time.monotonic() - started) * 1000
                if "started" in locals()
                else 0.0,
            )
        except Exception as exc:
            _fail(
                f"unexpected {type(exc).__name__}",
                dispatch_id=request.dispatch_id,
                phase="code",
                error_type=type(exc).__name__,
            )
        return ExecuteAgentResponse(
            RECEIPT_VERSION,
            request.dispatch_id,
            request.input_sha,
            request.spec,
            self.declared_runtime_version,
            0,
            _receipt_telemetry(self.last_usage),
        )

    def execute_review(self, request: ExecuteAgentRequest, bundle_path: Path) -> str:
        request.validate()
        if (
            request.spec.runtime != "codex"
            or request.spec.provider != "openai"
            or request.spec.effort not in _ALLOWED_EFFORTS
        ):
            raise RuntimeExecutionError("unsupported Codex selection")
        if (
            not isinstance(bundle_path, Path)
            or bundle_path.is_symlink()
            or not bundle_path.is_file()
        ):
            _fail("invalid review bundle path")
        try:
            bundle_data = json.loads(bundle_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            _fail("unreadable review bundle")
        if not isinstance(bundle_data, dict):
            _fail("review bundle must be a JSON object")

        env = dict(os.environ)
        env.pop("CODEX_API_KEY", None)
        env.pop("OPENAI_API_KEY", None)
        try:
            try:
                codex_home = Path(env["CODEX_HOME"])
            except KeyError:
                _fail("missing CODEX_HOME")
            if not codex_home.is_absolute() or codex_home.is_symlink():
                _fail("invalid Codex auth directory")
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
            review_prompt = build_review_prompt(request.prompt, bundle_data)
            with TemporaryDirectory(prefix="codex-review-") as scratch:
                scratch_path = Path(scratch)
                env["HOME"] = scratch
                output_path = scratch_path / "verdict.json"
                cmd = [
                    "codex",
                    "exec",
                    "-c",
                    'cli_auth_credentials_store="file"',
                    "--ephemeral",
                    "--ignore-user-config",
                    "--ignore-rules",
                    "--skip-git-repo-check",
                    "--sandbox",
                    "read-only",
                    # Read-only sandboxing still permits credential reads. Remove
                    # command, local-reader and indirect tool surfaces for review.
                    "--disable",
                    "shell_tool",
                    "--disable",
                    "unified_exec",
                    "--disable",
                    "view_image",
                    "--disable",
                    "code_mode",
                    "--disable",
                    "code_mode_host",
                    "--disable",
                    "multi_agent",
                    "--disable",
                    "apps",
                    "--disable",
                    "plugins",
                    "--disable",
                    "browser_use",
                    "--disable",
                    "computer_use",
                    "-c",
                    'web_search="disabled"',
                    "--model",
                    request.spec.model,
                ]
                if request.spec.effort is not None:
                    cmd.extend(
                        ["-c", f'model_reasoning_effort="{request.spec.effort}"']
                    )
                cmd.extend(["--output-last-message", str(output_path), "-"])
                started = time.monotonic()
                result = subprocess.run(
                    cmd,
                    input=review_prompt,
                    cwd=scratch,
                    text=True,
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=timeout,
                    check=False,
                )
                check_cli_subprocess_result(
                    result,
                    logger=_LOGGER,
                    runtime_label="Codex",
                    runtime_name="codex",
                    dispatch_id=request.dispatch_id,
                    phase="review",
                    duration_ms=(time.monotonic() - started) * 1000,
                )
                self.last_usage = parse_cli_usage(
                    "codex",
                    stderr=getattr(result, "stderr", None),
                )
                try:
                    verdict = json.loads(output_path.read_text(encoding="utf-8"))
                except (OSError, TypeError, ValueError):
                    _fail(
                        "missing or non-JSON review output",
                        dispatch_id=request.dispatch_id,
                        phase="review",
                    )
                if not isinstance(verdict, dict):
                    _fail(
                        "review verdict must be a JSON object",
                        dispatch_id=request.dispatch_id,
                        phase="review",
                    )
                if (
                    verdict.get("verdict")
                    not in ("APPROVED", "CHANGES_REQUESTED", "ESCALATED")
                    or not isinstance(verdict.get("summary"), str)
                    or not verdict["summary"].strip()
                    or not isinstance(verdict.get("findings"), list)
                    or not isinstance(verdict.get("prior_resolutions"), dict)
                    or type(verdict.get("blocking_count")) is not int
                    or verdict["blocking_count"] < 0
                    or verdict.get("reviewed_head_sha") != request.input_sha
                ):
                    _fail(
                        "review verdict has invalid fields",
                        dispatch_id=request.dispatch_id,
                        phase="review",
                    )
                return json.dumps(verdict, separators=(",", ":"), sort_keys=True)
        except RuntimeExecutionError:
            raise
        except subprocess.TimeoutExpired as exc:
            handle_cli_subprocess_timeout(
                exc,
                logger=_LOGGER,
                runtime_label="Codex",
                runtime_name="codex",
                dispatch_id=request.dispatch_id,
                phase="review",
                duration_ms=(time.monotonic() - started) * 1000
                if "started" in locals()
                else 0.0,
            )
        except Exception as exc:
            _fail(
                f"unexpected {type(exc).__name__}",
                dispatch_id=request.dispatch_id,
                phase="review",
                error_type=type(exc).__name__,
            )
