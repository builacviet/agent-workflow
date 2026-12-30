"""Layer: Infrastructure
Responsibility: Execute the Antigravity CLI (agy) for coding and read-only review inside the worker container.
Dependencies: Neutral wire DTOs, canonical errors and standard-library process/filesystem I/O.
"""

import json
import logging
import os
import stat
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
    PLUGIN_EFFORT_ENV,
    PLUGIN_MODEL_ENV,
    PLUGIN_RUNTIME_ENV,
    build_review_prompt,
    check_cli_subprocess_result,
    extract_verdict_json,
    fail_cli_execution,
    handle_cli_subprocess_timeout,
)

_LOGGER = logging.getLogger(__name__)
_AGY_EFFORT_LEVELS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")


def _validate_model_effort_contract(model: str, effort: str | None) -> None:
    if effort is None:
        return
    for level in _AGY_EFFORT_LEVELS:
        if model.endswith(f"-{level}") and effort != level:
            raise RuntimeExecutionError(
                f"contradictory Agy model/effort combination: model={model!r} effort={effort!r}"
            )


_REVIEW_VERDICT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "verdict": {
            "type": "string",
            "enum": ["APPROVED", "CHANGES_REQUESTED", "ESCALATED"],
        },
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "finding_id": {"type": "string"},
                    "severity": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "critical"],
                    },
                    "acceptance_criterion": {"type": "string"},
                    "file_path": {"type": "string"},
                    "line": {"type": "integer", "minimum": 1},
                    "description": {"type": "string"},
                    "suggested_correction": {"type": "string"},
                    "required_verification": {"type": "string"},
                },
                "required": [
                    "finding_id",
                    "severity",
                    "acceptance_criterion",
                    "file_path",
                    "description",
                    "suggested_correction",
                    "required_verification",
                ],
                "additionalProperties": False,
            },
        },
        "prior_resolutions": {
            "type": "object",
            "additionalProperties": {
                "type": "string",
                "enum": ["FIXED", "NOT_FIXED", "PARTIALLY_FIXED", "NOT_VERIFIED"],
            },
        },
        "blocking_count": {"type": "integer", "minimum": 0},
        "reviewed_head_sha": {"type": "string"},
    },
    "required": [
        "verdict",
        "summary",
        "findings",
        "prior_resolutions",
        "blocking_count",
        "reviewed_head_sha",
    ],
    "additionalProperties": True,
}


def _fail(
    reason: str,
    *,
    dispatch_id: str | None = None,
    phase: str = "code",
    error_type: str | None = None,
) -> NoReturn:
    fail_cli_execution(
        logger=_LOGGER,
        runtime_label="Agy",
        runtime_name="agy",
        reason=reason,
        dispatch_id=dispatch_id,
        phase=phase,
        error_type=error_type,
    )


def _validate_review_auth_dir(auth_dir: Path) -> None:
    if (
        auth_dir.is_symlink()
        or not auth_dir.is_dir()
        or not os.access(auth_dir, os.W_OK)
    ):
        _fail("missing agy auth directory")

    # The CLI sees the volume directly, so reject entries the old copy omitted.
    directories = [auth_dir]
    while directories:
        for entry in directories.pop().iterdir():
            mode = entry.lstat().st_mode
            if stat.S_ISDIR(mode):
                directories.append(entry)
            elif not stat.S_ISREG(mode):
                _fail("invalid entry in agy auth directory")


def _extract_verdict_json(raw_stdout: object) -> str:
    return extract_verdict_json(raw_stdout, fail_fn=_fail)


class AgyCliExecutor:
    # Declared CLI version from docker/agy-runtime.Dockerfile; never observed telemetry.
    declared_runtime_version = "1.5.28"

    def __init__(self) -> None:
        self.last_usage: CliUsageMetrics = CliUsageMetrics()

    def execute(self, request: ExecuteAgentRequest) -> ExecuteAgentResponse:
        request.validate()
        if request.spec.runtime != "agy" or request.spec.provider != "google":
            raise RuntimeExecutionError("unsupported Agy selection")
        _validate_model_effort_contract(request.spec.model, request.spec.effort)
        env = dict(os.environ)
        env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
        env["SSH_TTY"] = "1"
        if env.get(PLUGIN_RUNTIME_ENV) != "agy":
            raise RuntimeExecutionError("Agy runtime differs from admitted plan")
        if env.get(PLUGIN_MODEL_ENV) != request.spec.model:
            raise RuntimeExecutionError("Agy model differs from admitted plan")
        if env.get(PLUGIN_EFFORT_ENV) != request.spec.effort:
            raise RuntimeExecutionError("Agy effort differs from admitted plan")
        try:
            home_raw = env.get("HOME", "")
            auth_dir = Path(home_raw) / ".gemini" if home_raw.strip() else None
            if auth_dir is None or auth_dir.is_symlink() or not auth_dir.is_dir():
                _fail("missing agy auth directory")
            try:
                runtime_limit = int(env.get("WFC_RUNTIME_SECONDS", "1800"))
            except ValueError:
                _fail("invalid WFC_RUNTIME_SECONDS")
            timeout = min(request.deadline - time.time(), runtime_limit)
            if timeout <= 0:
                _fail("expired deadline")
            cmd = [
                "agy",
                "--print",
                request.prompt,
                "--mode",
                "auto",
                "--dangerously-skip-permissions",
                "--disable-slash-commands",
                "--log-file",
                "/tmp/agy.log",
                "--model",
                request.spec.model,
            ]
            if request.spec.effort is not None:
                cmd.extend(["--effort", request.spec.effort])
            started = time.monotonic()
            result = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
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
                runtime_label="Agy",
                runtime_name="agy",
                dispatch_id=request.dispatch_id,
                phase="code",
                duration_ms=(time.monotonic() - started) * 1000,
            )
            self.last_usage = parse_cli_usage(
                "agy",
                stderr=getattr(result, "stderr", None),
            )
        except RuntimeExecutionError:
            raise
        except subprocess.TimeoutExpired as exc:
            handle_cli_subprocess_timeout(
                exc,
                logger=_LOGGER,
                runtime_label="Agy",
                runtime_name="agy",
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
        if request.spec.runtime != "agy" or request.spec.provider != "google":
            raise RuntimeExecutionError("unsupported Agy selection")
        _validate_model_effort_contract(request.spec.model, request.spec.effort)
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
        env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
        env["SSH_TTY"] = "1"
        try:
            home_raw = env.get("HOME", "")
            if not home_raw.strip():
                _fail("missing agy auth directory")
            _validate_review_auth_dir(Path(home_raw) / ".gemini")

            try:
                runtime_limit = int(env.get("WFC_RUNTIME_SECONDS", "1800"))
            except ValueError:
                _fail("invalid WFC_RUNTIME_SECONDS")
            timeout = min(request.deadline - time.time(), runtime_limit)
            if timeout <= 0:
                _fail("expired deadline")

            review_prompt = build_review_prompt(request.prompt, bundle_data)
            cmd = [
                "agy",
                "--print",
                review_prompt,
                "--mode",
                "plan",
                "--disable-slash-commands",
                "--log-file",
                "/tmp/agy.log",
                "--model",
                request.spec.model,
                "--output-format",
                "json",
                "--json-schema",
                json.dumps(_REVIEW_VERDICT_SCHEMA, separators=(",", ":")),
            ]
            if request.spec.effort is not None:
                cmd.extend(["--effort", request.spec.effort])
            started = time.monotonic()
            result = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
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
                runtime_label="Agy",
                runtime_name="agy",
                dispatch_id=request.dispatch_id,
                phase="review",
                duration_ms=(time.monotonic() - started) * 1000,
            )
            self.last_usage = parse_cli_usage(
                "agy",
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
                runtime_label="Agy",
                runtime_name="agy",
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
