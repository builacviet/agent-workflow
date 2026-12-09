"""Layer: Composition
Responsibility: Wire the isolated verify_fast runner and git changed-file detector for CLI callers.
Dependencies: Application isolated test port and Infrastructure verify_fast implementation.
"""

from __future__ import annotations

from pathlib import Path

from agent_workflow.application.runtime.isolated_test import IIsolatedTestRunner
from agent_workflow.infrastructure.runtime.verify_fast import (
    PythonVerifyFastRunner,
    detect_git_changed_files,
)


def create_verify_fast_runner() -> IIsolatedTestRunner:
    """Create the default scoped Python isolated test runner."""
    return PythonVerifyFastRunner()


def detect_changed_files(source_root: Path) -> tuple[str, ...]:
    """Detect modified tracked files vs HEAD plus untracked files."""
    return detect_git_changed_files(source_root)
