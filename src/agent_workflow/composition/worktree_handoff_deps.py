"""Layer: Composition
Responsibility: Wire the Git worktree manager and handoff metadata collector for CLI callers.
Dependencies: Application worktree_handoff port and Infrastructure worktree_manager implementation.
"""

from __future__ import annotations

from pathlib import Path

from agent_workflow.application.runtime.worktree_handoff import IWorktreeManager
from agent_workflow.infrastructure.runtime.worktree_manager import (
    GitWorktreeManager,
    collect_git_handoff_metadata,
)


def create_worktree_manager() -> IWorktreeManager:
    """Create the default fail-closed Git worktree manager."""
    return GitWorktreeManager()


def collect_handoff_metadata(
    worktree_root: Path,
    base_sha: str,
) -> dict[str, object]:
    """Collect deterministic Git handoff metadata for a task worktree."""
    return collect_git_handoff_metadata(worktree_root, base_sha)
