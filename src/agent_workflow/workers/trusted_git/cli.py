"""Layer: Interfaces/CLI
Responsibility: Bound fixed trusted Git stages if the host Controller disappears.
Dependencies: Standard library and the worker-local Presentation entrypoint.
"""

import os
import subprocess
import sys


def main() -> int:
    if sys.argv[1:] not in (["prepare"], ["publish"]):
        raise SystemExit("expected prepare or publish")
    try:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "agent_workflow.workers.trusted_git.main",
                sys.argv[1],
            ],
            timeout=int(os.environ.get("WFC_RUNTIME_SECONDS", "1800")),
        ).returncode
    except subprocess.TimeoutExpired:
        return 124


if __name__ == "__main__":
    raise SystemExit(main())
