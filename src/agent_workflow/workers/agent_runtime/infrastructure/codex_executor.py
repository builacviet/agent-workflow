"""Layer: Infrastructure
Responsibility: Execute the fixed device-auth Codex CLI inside the worker workspace.
Dependencies: Neutral wire DTOs, canonical errors and standard-library process/filesystem I/O.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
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
    _readonly_auth_dir = Path("/run/agent-auth")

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

    def execute_review(self, request: ExecuteAgentRequest, bundle_path: Path) -> str:
        request.validate()
        if (
            request.spec.runtime != "codex"
            or request.spec.provider != "openai"
            or request.spec.effort is not None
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
            auth_dir = self._readonly_auth_dir
            if auth_dir.is_symlink():
                _fail("invalid Codex auth directory")
            if not auth_dir.is_dir():
                try:
                    auth_dir = Path(env["CODEX_HOME"])
                except KeyError:
                    _fail("missing CODEX_HOME")
                if auth_dir.is_symlink():
                    _fail("invalid Codex auth directory")
            auth = auth_dir / "auth.json"
            if auth.is_symlink() or not auth.is_file():
                _fail("missing device login")
            try:
                runtime_limit = int(env.get("WFC_RUNTIME_SECONDS", "1800"))
            except ValueError:
                _fail("invalid WFC_RUNTIME_SECONDS")
            timeout = min(request.deadline - time.time(), runtime_limit)
            if timeout <= 0:
                _fail("expired deadline")
            review_prompt = (
                f"{request.prompt}\n\n"
                "Do NOT run any shell commands, file readers, or other tools; "
                "all review evidence is already provided inline below.\n\n"
                "Return ONLY a single valid JSON object matching ReviewVerdictPayload "
                "with keys: verdict, summary, findings, prior_resolutions, "
                "blocking_count, reviewed_head_sha. "
                "verdict must be APPROVED, CHANGES_REQUESTED, or ESCALATED. "
                "Each finding has finding_id, severity (low, medium, high, critical), "
                "acceptance_criterion, file_path, optional positive integer line, "
                "description, suggested_correction, and required_verification. "
                "prior_resolutions maps prior finding IDs to FIXED, NOT_FIXED, "
                "PARTIALLY_FIXED, or NOT_VERIFIED; use {} when there are none. "
                "blocking_count must be a non-negative integer. "
                "reviewed_head_sha must be the exact reviewed HEAD.\n\n"
                f"Evidence bundle JSON:\n{json.dumps(bundle_data, sort_keys=True)}"
            )
            with TemporaryDirectory(prefix="codex-review-") as scratch:
                scratch_path = Path(scratch)
                codex_home = scratch_path / ".codex"
                codex_home.mkdir()
                (codex_home / "auth.json").write_bytes(auth.read_bytes())
                env["HOME"] = scratch
                env["CODEX_HOME"] = str(codex_home)
                output_path = scratch_path / "verdict.json"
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
                        "--output-last-message",
                        str(output_path),
                        "-",
                    ],
                    input=review_prompt,
                    cwd=scratch,
                    text=True,
                    env=env,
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
                try:
                    verdict = json.loads(output_path.read_text(encoding="utf-8"))
                except (OSError, TypeError, ValueError):
                    _fail("missing or non-JSON review output")
                if not isinstance(verdict, dict):
                    _fail("review verdict must be a JSON object")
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
                    _fail("review verdict has invalid fields")
                return json.dumps(verdict, separators=(",", ":"), sort_keys=True)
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
