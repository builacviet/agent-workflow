"""Layer: Infrastructure
Responsibility: Execute the Antigravity CLI (agy) for coding and read-only review inside the worker container.
Dependencies: Neutral wire DTOs, canonical errors and standard-library process/filesystem I/O.
"""

import json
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

PLUGIN_RUNTIME_ENV = "WFC_PLUGIN_RUNTIME"
PLUGIN_MODEL_ENV = "WFC_PLUGIN_MODEL"
PLUGIN_EFFORT_ENV = "WFC_PLUGIN_EFFORT"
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
_REQUIRED_VERDICT_KEYS = frozenset(
    {"verdict", "summary", "findings", "blocking_count", "reviewed_head_sha"}
)
_FENCED_JSON_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)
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
    message = f"Agy execution failed: {reason}"
    print(message, file=sys.stderr, flush=True)
    raise RuntimeExecutionError(message) from None


def _copy_regular_files(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for entry in src.iterdir():
        if entry.is_symlink():
            continue
        target = dst / entry.name
        if entry.is_dir():
            _copy_regular_files(entry, target)
        elif entry.is_file():
            target.write_bytes(entry.read_bytes())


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
    if "verdict" not in parsed:
        for envelope_key in ("structured_output", "result", "response"):
            if envelope_key in parsed:
                inner = parsed[envelope_key]
                if isinstance(inner, str):
                    text = inner.strip()
                    fenced = _FENCED_JSON_RE.match(text)
                    if fenced:
                        text = fenced.group(1)
                    try:
                        candidate = json.loads(text)
                    except (TypeError, ValueError):
                        _fail(f"non-JSON review {envelope_key} envelope")
                elif isinstance(inner, dict):
                    candidate = inner
                else:
                    _fail(f"invalid review {envelope_key} envelope")
                break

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
        or (
            "prior_resolutions" in candidate
            and not isinstance(candidate["prior_resolutions"], dict)
        )
        or type(blocking_count) is not int
        or blocking_count < 0
        or not isinstance(reviewed_head_sha, str)
        or not reviewed_head_sha.strip()
    ):
        _fail("review verdict has invalid field types")
    return json.dumps(candidate, separators=(",", ":"), sort_keys=True)


class AgyCliExecutor:
    # Declared CLI version from docker/agy-runtime.Dockerfile; never observed telemetry.
    declared_runtime_version = "1.5.28"
    _readonly_auth_dir = Path("/run/agent-auth")
    _tmp_home = Path("/tmp")

    def execute(self, request: ExecuteAgentRequest) -> ExecuteAgentResponse:
        request.validate()
        if request.spec.runtime != "agy" or request.spec.provider != "google":
            raise RuntimeExecutionError("unsupported Agy selection")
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
                "--model",
                request.spec.model,
            ]
            if request.spec.effort is not None:
                cmd.extend(["--effort", request.spec.effort])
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
        if request.spec.runtime != "agy" or request.spec.provider != "google":
            raise RuntimeExecutionError("unsupported Agy selection")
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
            readonly_auth = self._readonly_auth_dir
            if readonly_auth.is_symlink():
                _fail("invalid agy auth directory")
            if readonly_auth.is_dir():
                writable_auth = self._tmp_home / ".gemini"
                _copy_regular_files(readonly_auth, writable_auth)
                env["HOME"] = str(self._tmp_home)
            else:
                home_raw = env.get("HOME", "")
                auth_dir = Path(home_raw) / ".gemini" if home_raw.strip() else None
                if (
                    auth_dir is None
                    or auth_dir.is_symlink()
                    or not auth_dir.is_dir()
                    or not os.access(auth_dir, os.W_OK)
                ):
                    _fail("missing agy auth directory")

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
                "blocking_count, reviewed_head_sha.\n\n"
                f"Evidence bundle JSON:\n{json.dumps(bundle_data, sort_keys=True)}"
            )
            cmd = [
                "agy",
                "--print",
                review_prompt,
                "--mode",
                "plan",
                "--disable-slash-commands",
                "--model",
                request.spec.model,
                "--output-format",
                "json",
                "--json-schema",
                json.dumps(_REVIEW_VERDICT_SCHEMA, separators=(",", ":")),
            ]
            if request.spec.effort is not None:
                cmd.extend(["--effort", request.spec.effort])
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
