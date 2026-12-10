"""Layer: Interfaces/CLI
Responsibility: Dispatch fixed Code/Test/Probe stages in the trusted runtime image.
Dependencies: Standard library and explicit worker Composition/Presentation entrypoints.
"""

import os
import subprocess
import sys
from pathlib import Path
from typing import TextIO

from agent_workflow.application.exceptions import RuntimeExecutionError
from agent_workflow.workers.agent_runtime.composition.dependencies import (
    create_codex_execute_agent,
    create_gemini_execute_agent,
    create_gemini_executor,
)
from agent_workflow.workers.agent_runtime.interfaces.main import main as execute_main
from agent_workflow.workers.agent_runtime.interfaces.schemas import (
    MAX_REQUEST_CHARS,
    decode_request,
)


def run(args: list[str]) -> int:
    try:
        return subprocess.run(
            args, timeout=int(os.environ.get("WFC_RUNTIME_SECONDS", "1800"))
        ).returncode
    except subprocess.TimeoutExpired:
        return 124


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
        verdict_json = create_gemini_executor().execute_review(request, bundle_path)
        output.write(verdict_json + "\n")
        return 0
    except RuntimeExecutionError as exc:
        errors.write(f"{exc}\n")
        return 1
    except Exception:
        errors.write("review runtime failed\n")
        return 1


def main() -> int:
    if sys.argv[1:] == ["code"]:
        if os.environ.get("WFC_PLUGIN_GEMINI_MODEL"):
            return execute_main(use_case=create_gemini_execute_agent())
        return execute_main(use_case=create_codex_execute_agent())
    if sys.argv[1:] == ["review"]:
        return _run_review()
    if sys.argv[1:] == ["test"]:
        return run(["python", "-m", "pytest", "-q"])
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
