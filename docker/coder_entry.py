"""Layer: Interfaces/CLI
Responsibility: Route existing image stages and delegate typed code execution.
Dependencies: Standard library and explicit worker Composition/Presentation entrypoints.
"""

import os
import subprocess
import sys
from pathlib import Path


def run(args: list[str]) -> int:
    # Also bounds the container if the host controller dies after Docker launch.
    try:
        return subprocess.run(
            args, timeout=int(os.environ.get("WFC_RUNTIME_SECONDS", "1800"))
        ).returncode
    except subprocess.TimeoutExpired:
        return 124


if sys.argv[1:] in (["prepare"], ["publish"]):
    raise SystemExit(
        run(["python", "-m", "agent_workflow.workers.trusted_git.main", sys.argv[1]])
    )
if sys.argv[1:] == ["probe"]:
    Path(os.environ["CODEX_HOME"]).mkdir(parents=True, exist_ok=True)
    probe = """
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
    raise SystemExit(
        run(
            [
                "codex",
                "-c",
                'sandbox_mode="workspace-write"',
                "sandbox",
                "--",
                "python",
                "-c",
                probe,
            ]
        )
    )
if sys.argv[1:] == ["test"]:
    raise SystemExit(run(["python", "-m", "pytest", "-q"]))
if sys.argv[1:] != ["code"]:
    raise SystemExit("expected code or test")


# Trusted image configuration selects the fixed executor, never the wire request.
def code() -> int:
    from agent_workflow.workers.agent_runtime.composition.dependencies import (
        create_codex_execute_agent,
    )
    from agent_workflow.workers.agent_runtime.interfaces.main import main

    return main(use_case=create_codex_execute_agent())


raise SystemExit(code())
