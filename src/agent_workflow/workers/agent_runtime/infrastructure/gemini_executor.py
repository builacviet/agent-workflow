"""Layer: Infrastructure
Responsibility: Execute the Gemini CLI for coding and read-only review inside the worker container.
Dependencies: Neutral wire DTOs, canonical errors and standard-library process/filesystem I/O.
"""

import json
import logging
import os
import subprocess
import time
from pathlib import Path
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
    PLUGIN_MODEL_ENV,
    PLUGIN_RUNTIME_ENV,
    build_review_prompt,
    check_cli_subprocess_result,
    extract_verdict_json,
    fail_cli_execution,
    handle_cli_subprocess_timeout,
)

_LOGGER = logging.getLogger(__name__)


def _fail(
    reason: str,
    *,
    dispatch_id: str | None = None,
    phase: str = "code",
    error_type: str | None = None,
) -> NoReturn:
    fail_cli_execution(
        logger=_LOGGER,
        runtime_label="Gemini",
        runtime_name="gemini",
        reason=reason,
        dispatch_id=dispatch_id,
        phase=phase,
        error_type=error_type,
    )


def _extract_verdict_json(raw_stdout: object) -> str:
    return extract_verdict_json(raw_stdout, fail_fn=_fail, envelope_keys=("response",))


class GeminiCliExecutor:
    # Declared package version from docker/gemini-runtime.Dockerfile; never observed telemetry.
    declared_runtime_version = "0.73.0"
    _tmp_home = Path("/tmp")

    def __init__(self) -> None:
        self.last_usage: CliUsageMetrics = CliUsageMetrics()

    def execute(self, request: ExecuteAgentRequest) -> ExecuteAgentResponse:
        request.validate()
        if (
            request.spec.runtime != "gemini"
            or request.spec.provider != "google"
            or request.spec.effort is not None
        ):
            raise RuntimeExecutionError("unsupported Gemini selection")
        env = dict(os.environ)
        env.pop("GOOGLE_API_KEY", None)
        if env.get(PLUGIN_RUNTIME_ENV) != "gemini":
            raise RuntimeExecutionError("Gemini runtime differs from admitted plan")
        if env.get(PLUGIN_MODEL_ENV) != request.spec.model:
            raise RuntimeExecutionError("Gemini model differs from admitted plan")
        try:
            api_key = env.get("GEMINI_API_KEY")
            if not isinstance(api_key, str) or not api_key.strip():
                _fail("missing GEMINI_API_KEY")
            try:
                runtime_limit = int(env.get("WFC_RUNTIME_SECONDS", "1800"))
            except ValueError:
                _fail("invalid WFC_RUNTIME_SECONDS")
            timeout = min(request.deadline - time.time(), runtime_limit)
            if timeout <= 0:
                _fail("expired deadline")
            started = time.monotonic()
            result = subprocess.run(
                [
                    "gemini",
                    "--model",
                    request.spec.model,
                    "--yolo",
                    "--skip-trust",
                    "-p",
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
            check_cli_subprocess_result(
                result,
                logger=_LOGGER,
                runtime_label="Gemini",
                runtime_name="gemini",
                dispatch_id=request.dispatch_id,
                phase="code",
                duration_ms=(time.monotonic() - started) * 1000,
            )
            self.last_usage = parse_cli_usage(
                "gemini",
                stderr=getattr(result, "stderr", None),
            )
        except RuntimeExecutionError:
            raise
        except subprocess.TimeoutExpired as exc:
            handle_cli_subprocess_timeout(
                exc,
                logger=_LOGGER,
                runtime_label="Gemini",
                runtime_name="gemini",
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
            request.spec.runtime != "gemini"
            or request.spec.provider != "google"
            or request.spec.effort is not None
        ):
            raise RuntimeExecutionError("unsupported Gemini selection")
        if (
            not isinstance(bundle_path, Path)
            or bundle_path.is_symlink()
            or not bundle_path.is_file()
        ):
            _fail("invalid review bundle path")
        try:
            bundle_raw = bundle_path.read_text(encoding="utf-8")
            bundle_data = json.loads(bundle_raw)
        except (OSError, TypeError, ValueError):
            _fail("unreadable review bundle")
        if not isinstance(bundle_data, dict):
            _fail("review bundle must be a JSON object")

        env = dict(os.environ)
        env.pop("GOOGLE_API_KEY", None)
        try:
            api_key = env.get("GEMINI_API_KEY")
            if not isinstance(api_key, str) or not api_key.strip():
                _fail("missing GEMINI_API_KEY")
            home_raw = env.get("HOME", "")
            home_path = Path(home_raw) if home_raw.strip() else None
            if (
                home_path is None
                or not home_path.is_dir()
                or not os.access(home_path, os.W_OK)
            ):
                env["HOME"] = str(self._tmp_home)

            try:
                runtime_limit = int(env.get("WFC_RUNTIME_SECONDS", "1800"))
            except ValueError:
                _fail("invalid WFC_RUNTIME_SECONDS")
            timeout = min(request.deadline - time.time(), runtime_limit)
            if timeout <= 0:
                _fail("expired deadline")

            review_prompt = build_review_prompt(request.prompt, bundle_data)
            started = time.monotonic()
            result = subprocess.run(
                [
                    "gemini",
                    "--model",
                    request.spec.model,
                    "--skip-trust",
                    "--output-format",
                    "json",
                    "-p",
                    "-",
                ],
                input=review_prompt,
                text=True,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
            )
            check_cli_subprocess_result(
                result,
                logger=_LOGGER,
                runtime_label="Gemini",
                runtime_name="gemini",
                dispatch_id=request.dispatch_id,
                phase="review",
                duration_ms=(time.monotonic() - started) * 1000,
            )
            self.last_usage = parse_cli_usage(
                "gemini",
                stdout=getattr(result, "stdout", None),
                stderr=getattr(result, "stderr", None),
            )
            return _extract_verdict_json(getattr(result, "stdout", None))
        except RuntimeExecutionError:
            raise
        except subprocess.TimeoutExpired as exc:
            handle_cli_subprocess_timeout(
                exc,
                logger=_LOGGER,
                runtime_label="Gemini",
                runtime_name="gemini",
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
