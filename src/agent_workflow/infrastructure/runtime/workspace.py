"""Layer: Infrastructure
Responsibility: Prepare runtime workspaces and validate source snapshots and Worker results.
Dependencies: Application runtime contracts, Domain SHA validation and filesystem APIs.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.runtime.ports import PublishedResult, WorkerEnvelope
from agent_workflow.budget import check_deadline
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.exceptions import BusinessRuleError, DomainError
from agent_workflow.domain.workflow_identity import REPOSITORY, validate_sha
from agent_workflow.infrastructure.config.resolved_controller import WorkerSettings
from agent_workflow.infrastructure.runtime.worker_config import (
    is_linked as is_linked,
)
from agent_workflow.infrastructure.runtime.worker_config import (
    resolve_dynamic_task_settings,
    safe_path,
)

GENERATED = {
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    "node_modules",
    "dist",
    ".vite",
}
MAX_SNAPSHOT_FILES = 10_000
MAX_SNAPSHOT_FILE_BYTES = 16 * 1024 * 1024
MAX_SNAPSHOT_TOTAL_BYTES = 64 * 1024 * 1024


def source_digest(root: Path) -> str:
    """Hash a bounded snapshot without allocating file content on the host."""
    digest = hashlib.sha256()
    file_count = 0
    total_bytes = 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        check_deadline()
        dirs.sort()
        for name in list(dirs):
            if is_linked(Path(directory) / name):
                raise RuntimeContractError("linked source directory")
            if name in GENERATED:
                dirs.remove(name)
        for name in sorted(files):
            check_deadline()
            path = Path(directory) / name
            info = path.lstat()
            if is_linked(path) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise RuntimeContractError("unsafe source file")
            file_count += 1
            total_bytes += info.st_size
            if (
                file_count > MAX_SNAPSHOT_FILES
                or info.st_size > MAX_SNAPSHOT_FILE_BYTES
                or total_bytes > MAX_SNAPSHOT_TOTAL_BYTES
            ):
                raise RuntimeContractError(
                    "source snapshot exceeds bounded file or byte budget"
                )
            name_bytes = path.relative_to(root).as_posix().encode("utf-8")
            digest.update(len(name_bytes).to_bytes(8, "big"))
            digest.update(name_bytes)
            digest.update(info.st_size.to_bytes(8, "big"))
            with path.open("rb") as handle:
                remaining = info.st_size
                while remaining:
                    check_deadline()
                    chunk = handle.read(min(65536, remaining))
                    if not chunk:
                        raise RuntimeContractError("source file changed while hashing")
                    digest.update(chunk)
                    remaining -= len(chunk)
                if handle.read(1):
                    raise RuntimeContractError("source file grew while hashing")
            if path.stat().st_size != info.st_size:
                raise RuntimeContractError("source file size changed while hashing")
    return digest.hexdigest()


class RuntimeWorkspace:
    def __init__(self, config: WorkerSettings) -> None:
        self.config = config

    source_digest = staticmethod(source_digest)

    def _ensure_dynamic_worktree(self, worktree: str) -> None:
        raw_root = self.config.worktrees_root
        if not isinstance(raw_root, str) or not raw_root.strip():
            raise RuntimeContractError("worktrees_root required for dynamic task")
        wt_root = Path(raw_root)
        if not wt_root.exists() or is_linked(wt_root) or not wt_root.is_dir():
            raise RuntimeContractError("dedicated canonical worktrees_root required")
        wt_root_resolved = wt_root.resolve(strict=True)
        task_path = Path(worktree)
        for parent in task_path.parents:
            if parent == wt_root or parent == wt_root_resolved:
                break
            if parent.exists() and is_linked(parent):
                raise RuntimeContractError("linked worktree parent")
        task_resolved = task_path.resolve(strict=False)
        if (
            not task_resolved.is_relative_to(wt_root_resolved)
            or task_resolved == wt_root_resolved
        ):
            raise RuntimeContractError("dynamic worktree escapes worktrees_root")
        if task_path.exists() or task_path.is_symlink():
            if is_linked(task_path) or not task_path.is_dir():
                raise RuntimeContractError("unsafe dynamic worktree")
        else:
            task_path.mkdir(parents=False, mode=0o755, exist_ok=True)

    def prepare_stage(
        self, claim: DispatchClaim, context: dict
    ) -> tuple[Path, WorkerEnvelope]:
        try:
            configured = DispatchIdentity(
                self.config.app_id,
                self.config.installation_id,
                self.config.app_slug,
                self.config.bot_id,
            )
        except (KeyError, BusinessRuleError):
            raise RuntimeContractError("invalid configured dispatch identity") from None
        if type(claim.identity) is not DispatchIdentity or configured != claim.identity:
            raise RuntimeContractError(
                "configured dispatch identity differs from claim"
            )
        task_id = context["task_id"]
        is_dynamic = task_id not in self.config.tasks
        if not is_dynamic:
            task = self.config.tasks[task_id]
        else:
            task = resolve_dynamic_task_settings(self.config, task_id, context)
        if type(task.handoff_path) is not str:
            raise RuntimeContractError("unsafe handoff_path")
        try:
            handoff = safe_path(task.handoff_path)
        except InvalidApplicationRequestError:
            raise RuntimeContractError("unsafe handoff_path") from None
        if not any(
            handoff == prefix.rstrip("/")
            or handoff.startswith(prefix.rstrip("/") + "/")
            for prefix in task.write_paths
            if prefix.rstrip("/")
        ):
            raise RuntimeAdmissionError("unauthorized handoff path")
        if is_dynamic:
            self._ensure_dynamic_worktree(task.worktree)
        stage = Path(task.worktree) / ".runtime" / "dispatch" / claim.dispatch_id
        root = Path(task.worktree).resolve(strict=True)
        if not stage.resolve().is_relative_to(root):
            raise RuntimeContractError("dispatch path escapes allowed worktree")
        for parent in stage.parents:
            if parent == root:
                break
            if parent.exists() and is_linked(parent):
                raise RuntimeContractError("linked dispatch parent")
        stage.mkdir(parents=True, mode=0o700)
        stage.chmod(0o777)
        envelope: WorkerEnvelope = {
            "context": context,
            "input_sha": claim.input_sha,
            "deadline": claim.deadline,
            "write_paths": list(task.write_paths),
            "handoff_path": task.handoff_path,
            "app_id": claim.identity.app_id,
            "installation_id": claim.identity.installation_id,
            "app_slug": claim.identity.app_slug,
            "bot_id": claim.identity.bot_id,
        }
        return stage, envelope

    @staticmethod
    def source(stage: Path) -> Path:
        source = stage / "source"
        if not source.is_dir() or is_linked(source):
            raise RuntimeContractError("worker source missing or linked")
        return source

    @staticmethod
    def check_source_digest(source: Path, expected: str) -> None:
        if source_digest(source) != expected:
            raise RuntimeContractError("test phase mutated source")

    def validated_result(
        self, stage: Path, claim: DispatchClaim, context: dict
    ) -> PublishedResult:
        result_path = stage / "result.json"
        if is_linked(result_path) or result_path.stat().st_size > 65536:
            raise RuntimeContractError("unsafe worker result")
        result = json.loads(result_path.read_text())
        required = {
            "task_id",
            "repository",
            "branch",
            "base_sha",
            "head_sha",
            "input_sha",
            "pr_url",
        }
        if not isinstance(result, dict) or not required.issubset(result):
            raise RuntimeContractError("incomplete worker result")
        if not isinstance(result["pr_url"], str) or not re.fullmatch(
            rf"https://github\.com/{re.escape(REPOSITORY)}/pull/[1-9][0-9]*",
            result["pr_url"],
        ):
            raise RuntimeContractError("worker PR reference differs from repository")
        try:
            validate_sha(result["head_sha"])
        except DomainError:
            raise RuntimeContractError(
                "a full lowercase 40-character commit SHA is required"
            ) from None
        for field in ("task_id", "repository", "branch", "base_sha"):
            if result[field] != context[field]:
                raise RuntimeContractError("worker result differs from authorized task")
        if result["input_sha"] != claim.input_sha:
            raise RuntimeContractError("worker result input mismatch")
        return PublishedResult(result["head_sha"], result["pr_url"])
