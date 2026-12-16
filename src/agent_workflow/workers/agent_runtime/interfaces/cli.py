"""Layer: Interfaces/CLI
Responsibility: Dispatch fixed Code/Test/Probe stages in the trusted runtime image.
Dependencies: Standard library and explicit worker Composition/Presentation entrypoints.
"""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, TextIO

from agent_workflow.application.exceptions import RuntimeExecutionError
from agent_workflow.contracts.agent_runtime import ExecuteAgentRequest
from agent_workflow.workers.agent_runtime.application.use_cases.execute_agent import (
    ExecuteAgent,
)
from agent_workflow.workers.agent_runtime.composition.dependencies import (
    create_agy_execute_agent,
    create_agy_executor,
    create_codex_execute_agent,
    create_codex_executor,
    create_gemini_execute_agent,
    create_gemini_executor,
)
from agent_workflow.workers.agent_runtime.interfaces.main import main as execute_main
from agent_workflow.workers.agent_runtime.interfaces.schemas import (
    MAX_REQUEST_CHARS,
    decode_request,
)


class _ReviewExecutor(Protocol):
    def execute_review(
        self, request: ExecuteAgentRequest, bundle_path: Path
    ) -> str: ...


_CODE_AGENT_FACTORIES: dict[str, Callable[[], ExecuteAgent]] = {
    "codex": lambda: create_codex_execute_agent(),
    "gemini": lambda: create_gemini_execute_agent(),
    "agy": lambda: create_agy_execute_agent(),
}
_REVIEW_EXECUTOR_FACTORIES: dict[str, Callable[[], _ReviewExecutor]] = {
    "codex": lambda: create_codex_executor(),
    "gemini": lambda: create_gemini_executor(),
    "agy": lambda: create_agy_executor(),
}


def run(args: list[str]) -> int:
    try:
        return subprocess.run(
            args, timeout=int(os.environ.get("WFC_RUNTIME_SECONDS", "1800"))
        ).returncode
    except subprocess.TimeoutExpired:
        return 124


def _run_scoped_tests(
    *, stdin: TextIO | None = None, stderr: TextIO | None = None
) -> int:
    source = sys.stdin if stdin is None else stdin
    errors = sys.stderr if stderr is None else stderr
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
        for target in targets:
            if not isinstance(target, str):
                raise ValueError
            parts = target.split("/")
            name = parts[-1]
            if (
                len(parts) < 2
                or parts[0] != "tests"
                or any(part in {"", ".", ".."} for part in parts)
                or not name.endswith(".py")
                or not (name.startswith("test_") or name.endswith("_test.py"))
                or any(c in target for c in "\\:*?[")
                or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in target)
                or target.startswith("-")
            ):
                raise ValueError
    except (ValueError, TypeError):
        errors.write("invalid scoped test request\n")
        return 1
    return run(["python", "-m", "pytest", "-q", "--", *targets])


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
        factory = _REVIEW_EXECUTOR_FACTORIES.get(request.spec.runtime)
        if factory is None:
            raise RuntimeExecutionError(
                f"unsupported review runtime: {request.spec.runtime}"
            )
        verdict_json = factory().execute_review(request, bundle_path)
        output.write(verdict_json + "\n")
        return 0
    except RuntimeExecutionError as exc:
        errors.write(f"{exc}\n")
        return 1
    except Exception:
        errors.write("review runtime failed\n")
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
        runtime_name = os.environ.get("WFC_PLUGIN_RUNTIME", "codex")
        factory = _CODE_AGENT_FACTORIES.get(runtime_name)
        if factory is None:
            sys.stderr.write("unsupported plugin runtime\n")
            return 1
        workspace = Path("/workspace")
        before = _snapshot_python_files(workspace)
        exit_code = execute_main(use_case=factory())
        if exit_code == 0:
            after = _snapshot_python_files(workspace)
            _format_modified_python_files(workspace, before, after)
        return exit_code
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
            ]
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
