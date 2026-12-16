"""Shared pytest fixtures for agent-workflow tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from agent_workflow import sandbox_state_paths


@pytest.fixture(autouse=True)
def _allow_tmp_path_on_linux_tmpfs(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Allow pytest tmp_path on Linux tmpfs without bypassing other checks."""
    if sys.platform != "linux":
        return
    test_file = Path(str(request.path)).name
    if test_file == "test_universal_sandbox.py" or "sandbox_state_paths" in test_file:
        return
    if "tmp_path" not in request.fixturenames:
        return

    tmp_path = Path(request.getfixturevalue("tmp_path"))
    orig_linux_mount_type = sandbox_state_paths._linux_mount_type

    def _patched_linux_mount_type(path: Path, mountinfo: str) -> str:
        fs_type = orig_linux_mount_type(path, mountinfo)
        if fs_type == "tmpfs":
            try:
                if path == tmp_path or tmp_path in path.parents:
                    return "ext4"
            except (OSError, ValueError):
                pass
        return fs_type

    monkeypatch.setattr(
        sandbox_state_paths,
        "_linux_mount_type",
        _patched_linux_mount_type,
    )
