"""Layer: Interfaces/CLI
Responsibility: Dispatch fixed Code/Test/Probe stages in the trusted runtime image.
Dependencies: Standard library and explicit worker Composition/Presentation entrypoints.
"""

import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import TextIO

from agent_workflow.contracts.exceptions import RuntimeExecutionError
from agent_workflow.workers.agent_runtime.application.cli_usage_parser import (
    CliUsageMetrics,
    encode_telemetry_line,
)
from agent_workflow.workers.agent_runtime.application.executor_helpers import (
    PLUGIN_RUNTIME_ENV,
    sanitize_diagnostic,
    sanitize_stderr,
)
from agent_workflow.workers.agent_runtime.composition.dependencies import (
    create_execute_agent,
    get_code_executor_factory,
    get_review_executor_factory,
)
from agent_workflow.workers.agent_runtime.interfaces.main import main as execute_main
from agent_workflow.workers.agent_runtime.interfaces.schemas import (
    MAX_REQUEST_CHARS,
    decode_request,
)

_LOGGER = logging.getLogger(__name__)


def _log_container_failed(
    *,
    phase: str,
    error_type: str,
    returncode: int,
    duration_ms: float,
    raw_stderr: bytes | str | None,
) -> None:
    stderr_tail = sanitize_stderr(raw_stderr)
    _LOGGER.error(
        "container_failed phase=%s returncode=%s duration_ms=%s stderr_tail=%s",
        phase,
        returncode,
        duration_ms,
        stderr_tail or "<empty>",
        extra={
            "event": "container_failed",
            "phase": phase,
            "error_type": error_type,
            "returncode": returncode,
            "duration_ms": duration_ms,
            "stderr_tail": stderr_tail or None,
        },
    )


def _emit_usage_telemetry(executor: object, errors: TextIO) -> None:
    usage = getattr(executor, "last_usage", None)
    if isinstance(usage, CliUsageMetrics):
        telemetry_line = encode_telemetry_line(usage)
        if telemetry_line is not None:
            errors.write(telemetry_line + "\n")
            errors.flush()


def run(args: list[str], *, phase: str = "test") -> int:
    started = time.monotonic()
    try:
        completed = subprocess.run(
            args,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=int(os.environ.get("WFC_RUNTIME_SECONDS", "1800")),
        )
        raw_stderr = getattr(completed, "stderr", None)
        if isinstance(raw_stderr, str) and raw_stderr:
            sys.stderr.write(raw_stderr)
            sys.stderr.flush()
        if completed.returncode != 0:
            _log_container_failed(
                phase=phase,
                error_type="CalledProcessError",
                returncode=completed.returncode,
                duration_ms=round((time.monotonic() - started) * 1000, 1),
                raw_stderr=raw_stderr,
            )
        return completed.returncode
    except subprocess.TimeoutExpired as exc:
        raw_stderr = getattr(exc, "stderr", None)
        if isinstance(raw_stderr, bytes):
            sys.stderr.write(raw_stderr.decode("utf-8", errors="replace"))
            sys.stderr.flush()
        elif isinstance(raw_stderr, str) and raw_stderr:
            sys.stderr.write(raw_stderr)
            sys.stderr.flush()
        _log_container_failed(
            phase=phase,
            error_type="TimeoutExpired",
            returncode=124,
            duration_ms=round((time.monotonic() - started) * 1000, 1),
            raw_stderr=raw_stderr,
        )
        return 124


_SAFE_NODE_SEGMENT_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\[[A-Za-z0-9_.,:+\-=/ ]+\])?$"
)


def _is_valid_test_target_relpath(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    return (
        len(parts) >= 2
        and parts[0] == "tests"
        and not any(part in {"", ".", ".."} for part in parts)
        and name.endswith(".py")
        and (name.startswith("test_") or name.endswith("_test.py"))
        and not any(c in path for c in "\\:*?[")
        and not any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in path)
        and not path.startswith("-")
    )


def _is_valid_test_target(target: object) -> bool:
    """Return True for safe relative pytest file paths or node IDs under tests/."""
    if not isinstance(target, str) or not target or target.startswith("-"):
        return False
    if "\\" in target or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in target):
        return False
    if "::" not in target:
        return _is_valid_test_target_relpath(target)
    parts = target.split("::")
    if len(parts) < 2 or not _is_valid_test_target_relpath(parts[0]):
        return False
    return all(
        segment and ".." not in segment and _SAFE_NODE_SEGMENT_RE.match(segment)
        for segment in parts[1:]
    )


def _run_scoped_tests(
    *, stdin: TextIO | None = None, stderr: TextIO | None = None
) -> int:
    source = sys.stdin if stdin is None else stdin
    errors = sys.stderr if stderr is None else stderr
    rejection_reason = "invalid_request_shape"
    rejected_count = 0
    try:
        raw = source.read(65537)
        if len(raw) > 65536:
            raise ValueError
        request = json.loads(raw)
        if not isinstance(request, dict) or set(request) != {"targets"}:
            raise ValueError
        targets = request["targets"]
        if not isinstance(targets, list) or not 1 <= len(targets) <= 50:
            raise ValueError
        invalid_targets = [
            target for target in targets if not _is_valid_test_target(target)
        ]
        if invalid_targets:
            rejected_count = len(invalid_targets)
            rejection_reason = "unsafe_target"
            raise ValueError
    except (ValueError, TypeError):
        errors.write(
            "invalid scoped test request: "
            f"reason={rejection_reason} rejected_targets={rejected_count}\n"
        )
        return 1
    return run(
        [
            "python",
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "--disable-warnings",
            "--maxfail=10",
            "--",
            *targets,
        ]
    )


def _run_code(
    *,
    runtime_name: str | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    workspace: Path = Path("/workspace"),
) -> int:
    selected_runtime = (
        os.environ.get(PLUGIN_RUNTIME_ENV) if runtime_name is None else runtime_name
    )
    errors = sys.stderr if stderr is None else stderr
    try:
        factory = get_code_executor_factory(selected_runtime)
    except KeyError:
        errors.write("unsupported plugin runtime\n")
        return 1
    executor = factory()
    before = _snapshot_python_files(workspace)
    io_kwargs: dict[str, TextIO] = {}
    if stdin is not None:
        io_kwargs["stdin"] = stdin
    if stdout is not None:
        io_kwargs["stdout"] = stdout
    if stderr is not None:
        io_kwargs["stderr"] = stderr
    exit_code = execute_main(
        use_case=create_execute_agent(executor),
        **io_kwargs,
    )
    if exit_code == 0:
        after = _snapshot_python_files(workspace)
        _format_modified_python_files(workspace, before, after)
    return exit_code


def _run_review(
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    source = sys.stdin if stdin is None else stdin
    output = sys.stdout if stdout is None else stdout
    errors = sys.stderr if stderr is None else stderr
    try:
        request = decode_request(source.read(MAX_REQUEST_CHARS + 1))
        bundle_env = os.environ.get("WFC_REVIEW_BUNDLE")
        if not isinstance(bundle_env, str) or not bundle_env.strip():
            raise RuntimeExecutionError("missing WFC_REVIEW_BUNDLE")
        bundle_path = Path(bundle_env)
        if bundle_path.is_symlink() or not bundle_path.is_file():
            raise RuntimeExecutionError("invalid WFC_REVIEW_BUNDLE file")
        try:
            factory = get_review_executor_factory(request.spec.runtime)
        except KeyError:
            raise RuntimeExecutionError(
                f"unsupported review runtime: {request.spec.runtime}"
            ) from None
        executor = factory()
        verdict_json = executor.execute_review(request, bundle_path)
        output.write(verdict_json + "\n")
        _emit_usage_telemetry(executor, errors)
        return 0
    except RuntimeExecutionError as exc:
        detail = sanitize_diagnostic(str(exc))
        _LOGGER.error(
            "review_runtime_failed phase=review error_type=%s detail=%s",
            type(exc).__name__,
            detail,
            extra={
                "event": "review_runtime_failed",
                "phase": "review",
                "error_type": type(exc).__name__,
            },
        )
        errors.write(f"{detail or 'review runtime failed'}\n")
        return 1
    except Exception as exc:
        detail = sanitize_diagnostic(str(exc))[:300]
        _LOGGER.error(
            "review_runtime_failed phase=review error_type=%s detail=%s",
            type(exc).__name__,
            detail,
            extra={
                "event": "review_runtime_failed",
                "phase": "review",
                "error_type": type(exc).__name__,
            },
        )
        suffix = f": {detail}" if detail else ""
        errors.write(f"review runtime failed ({type(exc).__name__}{suffix})\n")
        return 1


_SKIP_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".venv"})


def _snapshot_python_files(root: Path) -> dict[str, tuple[int, int]]:
    if not root.is_dir():
        return {}
    snapshot: dict[str, tuple[int, int]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in _SKIP_DIRS]
        for filename in filenames:
            if not filename.endswith(".py"):
                continue
            path = Path(dirpath) / filename
            try:
                stat = path.stat()
            except OSError:
                continue
            snapshot[path.relative_to(root).as_posix()] = (
                stat.st_mtime_ns,
                stat.st_size,
            )
    return snapshot


def _format_modified_python_files(
    root: Path,
    before: dict[str, tuple[int, int]],
    after: dict[str, tuple[int, int]],
) -> None:
    changed = sorted(rel for rel, meta in after.items() if before.get(rel) != meta)
    if not changed:
        return
    for cmd in (
        ["ruff", "check", "--no-cache", "--fix", "--quiet", "--", *changed],
        ["ruff", "format", "--no-cache", "--quiet", "--", *changed],
    ):
        try:
            subprocess.run(cmd, cwd=root, check=False, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return


def main() -> int:
    if sys.argv[1:] == ["code"]:
        return _run_code()
    if sys.argv[1:] == ["review"]:
        return _run_review()
    if sys.argv[1:] == ["test"]:
        return _run_scoped_tests()
    if sys.argv[1:] == ["probe"]:
        Path(os.environ["CODEX_HOME"]).mkdir(parents=True, exist_ok=True)
        return run(
            [
                "codex",
                "-c",
                'sandbox_mode="workspace-write"',
                "sandbox",
                "--",
                "python",
                "-c",
                PROBE,
            ],
            phase="probe",
        )
    raise SystemExit("expected code, review, test or probe")


PROBE = """
from pathlib import Path
allowed = Path('/workspace/.sandbox-probe')
allowed.write_text('allowed')
allowed.unlink()
try:
    Path('/home/coder/outside-workspace').write_text('forbidden')
except OSError as error:
    if error.errno not in {1, 13, 30}:
        raise
    print('SANDBOX_WRITE_ALLOWED_OUTSIDE_DENIED')
else:
    raise SystemExit('sandbox allowed an outside write')
"""


if __name__ == "__main__":
    raise SystemExit(main())
