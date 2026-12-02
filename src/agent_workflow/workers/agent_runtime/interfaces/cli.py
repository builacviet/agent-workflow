"""Layer: Interfaces/CLI
Responsibility: Dispatch fixed Code/Test/Probe stages in the trusted runtime image.
Dependencies: Standard library and explicit worker Composition/Presentation entrypoints.
"""

import os
import subprocess
import sys
from pathlib import Path

from agent_workflow.workers.agent_runtime.composition.dependencies import (
    create_codex_execute_agent,
)
from agent_workflow.workers.agent_runtime.interfaces.main import main as execute_main


def run(args: list[str]) -> int:
    try:
        return subprocess.run(
            args, timeout=int(os.environ.get("WFC_RUNTIME_SECONDS", "1800"))
        ).returncode
    except subprocess.TimeoutExpired:
        return 124


def main() -> int:
    if sys.argv[1:] == ["code"]:
        return execute_main(use_case=create_codex_execute_agent())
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
    raise SystemExit("expected code, test or probe")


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
