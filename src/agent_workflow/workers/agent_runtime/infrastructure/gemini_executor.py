"""Layer: Infrastructure
Responsibility: Execute the OAuth-only Gemini CLI for coding and read-only review inside the worker container.
Dependencies: Neutral wire DTOs, canonical errors and standard-library process/filesystem I/O.
"""

import json
import os
import re
import shutil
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

GEMINI_MODEL_ENV = "WFC_PLUGIN_GEMINI_MODEL"
_MAX_STDERR_CHARS = 500
_SECRET_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bya29\.[0-9A-Za-z._-]+\b"), "[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{8,}\b"), "[REDACTED]"),
    (
        re.compile(r"(?i)((?:api[_-]?key|token|secret|password)\s*[=:]\s*)[^\s,;\"']+"),
        r"\1[REDACTED]",
    ),
)
_OPTIONAL_AUTH_FILES = ("google_accounts.json", "settings.json")
_REQUIRED_VERDICT_KEYS = frozenset(
    {"verdict", "summary", "findings", "blocking_count", "reviewed_head_sha"}
)
_FENCED_JSON_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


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
    message = f"Gemini execution failed: {reason}"
    print(message, file=sys.stderr, flush=True)
    raise RuntimeExecutionError(message) from None


def _extract_verdict_json(raw_stdout: object) -> str:
    if not isinstance(raw_stdout, str) or not raw_stdout.strip():
        _fail("empty review output")
    try:
        parsed = json.loads(raw_stdout)
    except (TypeError, ValueError):
        _fail("non-JSON review output")
    if not isinstance(parsed, dict):
        _fail("review output must be a JSON object")

    candidate: object = parsed
    if "response" in parsed and "verdict" not in parsed:
        inner = parsed["response"]
        if isinstance(inner, str):
            text = inner.strip()
            fenced = _FENCED_JSON_RE.match(text)
            if fenced:
                text = fenced.group(1)
            try:
                candidate = json.loads(text)
            except (TypeError, ValueError):
                _fail("non-JSON review response envelope")
        elif isinstance(inner, dict):
            candidate = inner
        else:
            _fail("invalid review response envelope")

    if not isinstance(candidate, dict):
        _fail("review verdict must be a JSON object")
    if not _REQUIRED_VERDICT_KEYS.issubset(candidate.keys()):
        _fail("review verdict missing required fields")
    verdict = candidate.get("verdict")
    summary = candidate.get("summary")
    findings = candidate.get("findings")
    blocking_count = candidate.get("blocking_count")
    reviewed_head_sha = candidate.get("reviewed_head_sha")
    if (
        not isinstance(verdict, str)
        or not verdict.strip()
        or not isinstance(summary, str)
        or not isinstance(findings, list)
        or type(blocking_count) is not int
        or blocking_count < 0
        or not isinstance(reviewed_head_sha, str)
        or not reviewed_head_sha.strip()
    ):
        _fail("review verdict has invalid field types")
    return json.dumps(candidate, separators=(",", ":"), sort_keys=True)


class GeminiCliExecutor:
    # Declared package version from docker/gemini-runtime.Dockerfile; never observed telemetry.
    declared_runtime_version = "0.73.0"
    _readonly_auth_dir = Path("/run/agent-auth")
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
        env.pop("GEMINI_API_KEY", None)
        env.pop("GOOGLE_API_KEY", None)
        if env.get(GEMINI_MODEL_ENV) != request.spec.model:
            raise RuntimeExecutionError("Gemini model differs from admitted plan")
        try:
            try:
                home = Path(env["HOME"])
            except KeyError:
                _fail("missing HOME")
            oauth_creds = home / ".gemini" / "oauth_creds.json"
            if oauth_creds.is_symlink() or not oauth_creds.is_file():
                _fail("missing OAuth credentials")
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
        env.pop("GEMINI_API_KEY", None)
        env.pop("GOOGLE_API_KEY", None)
        try:
            readonly_creds = self._readonly_auth_dir / "oauth_creds.json"
            if readonly_creds.exists() or readonly_creds.is_symlink():
                if readonly_creds.is_symlink() or not readonly_creds.is_file():
                    _fail("invalid readonly OAuth credentials")
                writable_gemini_dir = self._tmp_home / ".gemini"
                writable_gemini_dir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(
                    readonly_creds, writable_gemini_dir / "oauth_creds.json"
                )
                for optional_name in _OPTIONAL_AUTH_FILES:
                    optional_src = self._readonly_auth_dir / optional_name
                    if not optional_src.is_symlink() and optional_src.is_file():
                        shutil.copyfile(
                            optional_src, writable_gemini_dir / optional_name
                        )
                env["HOME"] = str(self._tmp_home)
            else:
                try:
                    home = Path(env["HOME"])
                except KeyError:
                    _fail("missing HOME")
                oauth_creds = home / ".gemini" / "oauth_creds.json"
                if oauth_creds.is_symlink() or not oauth_creds.is_file():
                    _fail("missing OAuth credentials")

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
                snippet = _sanitize_stderr(getattr(result, "stderr", None))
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
            snippet = _sanitize_stderr(getattr(exc, "stderr", None))
            reason = f"timed out after {exc.timeout}s"
            if snippet:
                reason = f"{reason} (stderr: {snippet})"
            _fail(reason)
        except Exception as exc:
            _fail(f"unexpected {type(exc).__name__}")
