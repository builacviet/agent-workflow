"""Layer: Infrastructure
Responsibility: Detect running Docker worker containers for a dispatch ID.
Dependencies: Python standard library and Docker CLI subprocess adapter.
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable

_LOGGER = logging.getLogger(__name__)
_DISPATCH_LABEL = "org.agent-workflow.sandbox.dispatch"
_DEFAULT_TIMEOUT_SECONDS = 5.0


class DockerWorkerPresence:
    """Fail-safe Docker container presence check for orphan dispatch recovery."""

    def __init__(
        self,
        *,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._runner = runner
        self._timeout_seconds = timeout_seconds

    def is_running(self, dispatch_id: str) -> bool:
        """Return True if a worker container for dispatch_id is running (or unknown)."""
        clean = dispatch_id.strip()
        if not clean:
            return False
        checks = (
            (
                "docker",
                "ps",
                "--filter",
                "status=running",
                "--filter",
                f"label={_DISPATCH_LABEL}={clean}",
                "--format",
                "{{.ID}}",
            ),
            (
                "docker",
                "ps",
                "--filter",
                "status=running",
                "--filter",
                f"name=my-wfc-{clean}-",
                "--format",
                "{{.ID}}",
            ),
        )
        for cmd in checks:
            try:
                completed = self._runner(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=self._timeout_seconds,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                _LOGGER.warning(
                    "docker_worker_presence_unavailable dispatch=%s error_type=%s",
                    clean,
                    type(exc).__name__,
                )
                return True
            if completed.returncode != 0:
                _LOGGER.warning(
                    "docker_worker_presence_failed dispatch=%s returncode=%s",
                    clean,
                    completed.returncode,
                )
                return True
            if completed.stdout.strip():
                return True
        return False
