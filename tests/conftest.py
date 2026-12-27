"""Shared pytest fixtures for agent-workflow tests."""

from __future__ import annotations

import os
import sys
from collections.abc import MutableMapping
from pathlib import Path

import pytest

from agent_workflow import sandbox_state_paths

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def prepend_repo_src_to_pythonpath(
    environ: MutableMapping[str, str] | None = None,
    src_dir: Path | None = None,
) -> Path | None:
    """Prepend the repository src directory to PYTHONPATH without duplicating it."""
    target_env = os.environ if environ is None else environ
    repo_src = (
        Path(__file__).resolve().parent.parent / "src" if src_dir is None else src_dir
    )
    if not repo_src.is_dir():
        return None
    src_str = str(repo_src)
    existing = target_env.get("PYTHONPATH", "")
    parts = [p for p in existing.split(os.pathsep) if p] if existing else []
    if src_str not in parts:
        target_env["PYTHONPATH"] = os.pathsep.join([src_str, *parts])
    return repo_src


@pytest.fixture(scope="session", autouse=True)
def _prepend_repo_src_to_pythonpath() -> None:
    """Ensure child Python subprocesses resolve <repo>/src before container PYTHONPATH."""
    prepend_repo_src_to_pythonpath()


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
