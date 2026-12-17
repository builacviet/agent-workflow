"""Layer: Infrastructure
Responsibility: Execute the Gemini CLI for coding and read-only review inside the worker container.
Dependencies: Neutral wire DTOs, canonical errors and standard-library process/filesystem I/O.
"""

import json
import os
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
from agent_workflow.workers.agent_runtime.application.executor_helpers import (
    PLUGIN_MODEL_ENV,
    PLUGIN_RUNTIME_ENV,
    SafeRuntimeExecutionError,
    extract_verdict_json,
    sanitize_stderr,
)


def _fail(reason: str) -> NoReturn:
    message = f"Gemini execution failed: {reason}"
    print(message, file=sys.stderr, flush=True)
    raise SafeRuntimeExecutionError(message) from None


def _extract_verdict_json(raw_stdout: object) -> str:
    return extract_verdict_json(raw_stdout, fail_fn=_fail, envelope_keys=("response",))


class GeminiCliExecutor:
    # Declared package version from docker/gemini-runtime.Dockerfile; never observed telemetry.
    declared_runtime_version = "0.73.0"
    _tmp_home = Path("/tmp")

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
            returncode = result.returncode
            if type(returncode) is not int or returncode != 0:
                snippet = sanitize_stderr(getattr(result, "stderr", None))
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
            snippet = sanitize_stderr(getattr(exc, "stderr", None))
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

            review_prompt = (
                f"{request.prompt}\n\n"
                "Return ONLY a single valid JSON object matching ReviewVerdictPayload "
                "with keys: verdict, summary, findings, blocking_count, reviewed_head_sha.\n\n"
                f"Evidence bundle JSON:\n{json.dumps(bundle_data, sort_keys=True)}"
            )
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
            returncode = result.returncode
            if type(returncode) is not int or returncode != 0:
                snippet = sanitize_stderr(getattr(result, "stderr", None))
                if type(returncode) is not int:
                    reason = f"invalid returncode ({type(returncode).__name__})"
                else:
                    reason = f"exit code {returncode}"
                if snippet:
                    reason = f"{reason} (stderr: {snippet})"
                _fail(reason)
            return _extract_verdict_json(getattr(result, "stdout", None))
        except RuntimeExecutionError:
            raise
        except subprocess.TimeoutExpired as exc:
            snippet = sanitize_stderr(getattr(exc, "stderr", None))
            reason = f"timed out after {exc.timeout}s"
            if snippet:
                reason = f"{reason} (stderr: {snippet})"
            _fail(reason)
        except Exception as exc:
            _fail(f"unexpected {type(exc).__name__}")
