"""Opt-in real Docker verification. No GitHub/OpenAI credentials or v2 resources."""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import stat
import sys
import time
import uuid
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_workflow.app_config import AppConfig, WorkerSettings  # noqa: E402
from agent_workflow.application.dispatch.ports import DispatchClaim  # noqa: E402
from agent_workflow.application.exceptions import RuntimeExecutionError  # noqa: E402
from agent_workflow.domain.dispatch.identity import DispatchIdentity  # noqa: E402
from agent_workflow.domain.exceptions import BusinessRuleError  # noqa: E402
from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime  # noqa: E402
from agent_workflow.infrastructure.runtime.sandbox import SandboxManager  # noqa: E402
from agent_workflow.infrastructure.runtime.worker_config import safe_path  # noqa: E402
from agent_workflow.workers.trusted_git.infrastructure.repository import git  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trusted-git-image-id", required=True)
    parser.add_argument("--agent-runtime-image-id", required=True)
    args = parser.parse_args()
    scratch = ROOT / ".runtime" / "verification" / uuid.uuid4().hex
    stage = scratch / "source"
    stage.mkdir(parents=True)
    # Explicit Git inventory; ignored secrets/data are never read or mounted.
    inventory = git(
        ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard"
    )
    for raw in inventory.split(b"\0"):
        if not raw:
            continue
        relative = raw.decode()
        template = (
            relative == ".env.example"
            or relative.startswith(".runtime/")
            and relative.endswith(".example")
        )
        if relative != "AGENTS.md" and not template:
            safe_path(relative)
        source = ROOT / relative
        if not source.exists() and not source.is_symlink():
            continue  # tracked deletion in an uncommitted refactor
        if not stat.S_ISREG(source.lstat().st_mode):
            raise BusinessRuleError("smoke source contains a linked/nonregular file")
        target = stage / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    for directory, _, names in os.walk(stage):
        Path(directory).chmod(0o777)
        for name in names:
            (Path(directory) / name).chmod(0o666)
    profile = ROOT / "docker/coder-seccomp.json"
    dispatch = Mock()
    dispatch.is_pre_launch.return_value = False
    runtime = DockerRuntime(
        WorkerSettings(
            trusted_git_image_id=args.trusted_git_image_id,
            agent_runtime_image_id=args.agent_runtime_image_id,
            seccomp_profile=str(profile),
            seccomp_sha256=hashlib.sha256(profile.read_bytes()).hexdigest(),
        ),
        dispatch=dispatch,
        leadership_guard=lambda: True,
        sandbox=SandboxManager(AppConfig.from_env().sandbox_state_dir),
    )
    claim = DispatchClaim(
        uuid.uuid4().hex,
        "SMOKE",
        "0" * 40,
        time.time() + 120,
        0,
        identity=DispatchIdentity(1, 2, "fixture-app", 123),
    )
    try:
        print(runtime.run_stage(claim, stage, "probe").decode(), flush=True)
        runtime.stop(claim.dispatch_id)
        print(runtime.run_stage(claim, stage, "test").decode(), flush=True)
    finally:
        runtime.stop(claim.dispatch_id)
    timeout_stage = scratch / "timeout"
    timeout_stage.mkdir()
    timeout_stage.chmod(0o777)
    (timeout_stage / "test_timeout.py").write_text(
        "def test_sleep():\n    import time\n    time.sleep(30)\n"
    )
    claim = DispatchClaim(
        uuid.uuid4().hex,
        "SMOKE",
        "0" * 40,
        time.time() + 3,
        0,
        identity=DispatchIdentity(1, 2, "fixture-app", 123),
    )
    started = time.monotonic()
    try:
        try:
            runtime.run_stage(claim, timeout_stage, "test")
        except (BusinessRuleError, TimeoutError, RuntimeExecutionError):
            pass
        else:
            raise AssertionError("timeout probe unexpectedly completed")
    finally:
        runtime.stop(claim.dispatch_id)
    print(f"TIMEOUT_STOP_CONFIRMED ({time.monotonic() - started:.2f}s)")


if __name__ == "__main__":
    main()
