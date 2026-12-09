"""Layer: Infrastructure
Responsibility: Manage isolated Git task worktrees and collect deterministic Git handoff metadata.
Dependencies: Application worktree_handoff contracts, runtime symlink guards, and Python standard
library subprocess/pathlib/re.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath

from agent_workflow.application.runtime.worktree_handoff import (
    WorktreeLease,
    WorktreeRequest,
)
from agent_workflow.infrastructure.runtime.worker_config import is_linked

SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]

_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")


def _validate_existing_dir(path: Path, name: str) -> Path:
    if not isinstance(path, Path):
        raise ValueError(f"{name} must be a Path")
    if path.is_symlink():
        raise ValueError(f"{name} must not be a symlink: {path}")
    if not path.exists():
        raise ValueError(f"{name} does not exist: {path}")
    if is_linked(path):
        raise ValueError(f"{name} must not be a symlink or reparse point: {path}")
    if not path.is_dir():
        raise ValueError(f"{name} must be a directory: {path}")
    return path.resolve(strict=True)


def _validate_sha(base_sha: str, name: str = "base_sha") -> str:
    if not isinstance(base_sha, str) or not _HEX_SHA_RE.fullmatch(base_sha.strip()):
        raise ValueError(f"{name} must be a 7..40 character hex SHA")
    return base_sha.strip()


def _validate_branch(branch: str) -> str:
    if not isinstance(branch, str):
        raise ValueError("branch must be a string")
    cleaned = branch.strip()
    if (
        not cleaned
        or not _SAFE_BRANCH_RE.fullmatch(cleaned)
        or ".." in cleaned
        or "//" in cleaned
        or cleaned.startswith("-")
        or cleaned.endswith("/")
        or cleaned.endswith(".")
        or cleaned.endswith(".lock")
    ):
        raise ValueError(f"unsafe Git branch name: {branch!r}")
    if any(
        not seg or seg.startswith(".") or seg.startswith("-") or seg.endswith(".lock")
        for seg in cleaned.split("/")
    ):
        raise ValueError(f"unsafe Git branch segment: {branch!r}")
    return cleaned


def _validate_slug(slug: str) -> str:
    if not isinstance(slug, str):
        raise ValueError("slug must be a string")
    cleaned = slug.strip()
    if (
        not cleaned
        or not _SAFE_SLUG_RE.fullmatch(cleaned)
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or ":" in cleaned
        or cleaned.startswith("-")
        or cleaned.endswith(".")
    ):
        raise ValueError(f"unsafe worktree slug: {slug!r}")
    return cleaned


def _normalize_safe_rel_path(raw: str) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    normalized = raw.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized or ":" in normalized or "\x00" in normalized:
        return None
    pure = PurePosixPath(normalized)
    if pure.is_absolute():
        return None
    if any(part in {"", ".", ".."} for part in normalized.split("/")):
        return None
    return pure.as_posix()


def _resolve_contained_worktree(worktrees_root: Path, slug: str) -> Path:
    safe_slug = _validate_slug(slug)
    candidate = worktrees_root / safe_slug
    if candidate.is_symlink() or (candidate.exists() and is_linked(candidate)):
        raise ValueError(f"worktree target must not be a symlink: {candidate}")
    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(worktrees_root) or resolved == worktrees_root:
        raise ValueError(f"worktree target escapes worktrees_root: {candidate}")
    return resolved


def _run_git(
    runner: SubprocessRunner,
    args: Sequence[str],
    *,
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    return runner(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _format_git_error(
    args: Sequence[str], completed: subprocess.CompletedProcess[str]
) -> str:
    detail = (completed.stderr or completed.stdout or "").strip()
    cmd = "git " + " ".join(args)
    if detail:
        return f"{cmd} failed (exit {completed.returncode}): {detail}"
    return f"{cmd} failed (exit {completed.returncode})"


class GitWorktreeManager:
    """Fail-closed Git worktree manager implementing IWorktreeManager."""

    def __init__(self, *, runner: SubprocessRunner = subprocess.run) -> None:
        self._runner = runner

    def prepare(self, request: WorktreeRequest) -> WorktreeLease:
        repo_root = _validate_existing_dir(request.repo_root, "repo_root")
        worktrees_root = _validate_existing_dir(
            request.worktrees_root, "worktrees_root"
        )
        base_sha = _validate_sha(request.base_sha, "base_sha")
        branch = _validate_branch(request.branch)
        slug = _validate_slug(
            request.slug if request.slug is not None else request.task_id.lower()
        )
        worktree_path = _resolve_contained_worktree(worktrees_root, slug)

        verify_args = ["rev-parse", "--verify", f"{base_sha}^{{commit}}"]
        verify_res = _run_git(self._runner, verify_args, cwd=repo_root)
        if verify_res.returncode != 0 or not (verify_res.stdout or "").strip():
            raise RuntimeError(_format_git_error(verify_args, verify_res))
        resolved_base_sha = verify_res.stdout.strip()

        if worktree_path.is_symlink() or (
            worktree_path.exists() and is_linked(worktree_path)
        ):
            raise ValueError(f"worktree_path must not be a symlink: {worktree_path}")

        if worktree_path.exists():
            if not worktree_path.is_dir():
                raise ValueError(
                    f"worktree_path exists and is not a directory: {worktree_path}"
                )

            status_args = ["status", "--porcelain"]
            status_res = _run_git(self._runner, status_args, cwd=worktree_path)
            if status_res.returncode != 0:
                raise RuntimeError(_format_git_error(status_args, status_res))
            if (status_res.stdout or "").strip():
                raise RuntimeError(f"existing worktree is dirty: {worktree_path}")

            branch_args = ["rev-parse", "--abbrev-ref", "HEAD"]
            branch_res = _run_git(self._runner, branch_args, cwd=worktree_path)
            if branch_res.returncode != 0:
                raise RuntimeError(_format_git_error(branch_args, branch_res))
            current_branch = (branch_res.stdout or "").strip()
            if current_branch != branch:
                raise RuntimeError(
                    f"existing worktree branch {current_branch!r} does not match {branch!r}"
                )

            head_args = ["rev-parse", "HEAD"]
            head_res = _run_git(self._runner, head_args, cwd=worktree_path)
            if head_res.returncode != 0:
                raise RuntimeError(_format_git_error(head_args, head_res))
            current_head = (head_res.stdout or "").strip()
            if current_head.lower() != resolved_base_sha.lower():
                raise RuntimeError(
                    f"existing worktree HEAD {current_head!r} does not match base_sha {resolved_base_sha!r}"
                )

            return WorktreeLease(
                task_id=request.task_id,
                branch=branch,
                base_sha=resolved_base_sha,
                worktree_path=worktree_path,
                created=False,
            )

        add_args = [
            "worktree",
            "add",
            "-b",
            branch,
            str(worktree_path),
            resolved_base_sha,
        ]
        add_res = _run_git(self._runner, add_args, cwd=repo_root)
        if add_res.returncode != 0:
            raise RuntimeError(_format_git_error(add_args, add_res))

        return WorktreeLease(
            task_id=request.task_id,
            branch=branch,
            base_sha=resolved_base_sha,
            worktree_path=worktree_path,
            created=True,
        )

    def cleanup(
        self,
        repo_root: Path,
        worktree_path: Path,
        *,
        remove_branch: bool = False,
    ) -> bool:
        resolved_repo = _validate_existing_dir(repo_root, "repo_root")
        if not isinstance(worktree_path, Path):
            raise ValueError("worktree_path must be a Path")
        if worktree_path.is_symlink():
            raise ValueError(f"worktree_path must not be a symlink: {worktree_path}")
        if not worktree_path.exists():
            return False
        if is_linked(worktree_path):
            raise ValueError(
                f"worktree_path must not be a symlink or reparse point: {worktree_path}"
            )
        if not worktree_path.is_dir():
            raise ValueError(f"worktree_path must be a directory: {worktree_path}")

        resolved_wt = worktree_path.resolve(strict=True)
        if resolved_wt == resolved_repo:
            raise ValueError("refusing to remove main repository root")

        branch_res = _run_git(
            self._runner, ["rev-parse", "--abbrev-ref", "HEAD"], cwd=resolved_wt
        )
        branch_name = (
            (branch_res.stdout or "").strip() if branch_res.returncode == 0 else ""
        )
        if branch_name == "main":
            raise ValueError("refusing to cleanup worktree on main branch")

        remove_args = ["worktree", "remove", str(resolved_wt)]
        remove_res = _run_git(self._runner, remove_args, cwd=resolved_repo)
        if remove_res.returncode != 0:
            raise RuntimeError(_format_git_error(remove_args, remove_res))

        prune_args = ["worktree", "prune"]
        prune_res = _run_git(self._runner, prune_args, cwd=resolved_repo)
        if prune_res.returncode != 0:
            raise RuntimeError(_format_git_error(prune_args, prune_res))

        if remove_branch and branch_name and branch_name not in {"HEAD", "main"}:
            del_args = ["branch", "-d", branch_name]
            del_res = _run_git(self._runner, del_args, cwd=resolved_repo)
            if del_res.returncode != 0:
                raise RuntimeError(_format_git_error(del_args, del_res))

        return True


def collect_git_handoff_metadata(
    worktree_root: Path,
    base_sha: str,
    *,
    runner: SubprocessRunner = subprocess.run,
) -> dict[str, object]:
    """Collect head_sha, branch, sorted safe changed_files, and diff_stat vs base_sha."""
    resolved_wt = _validate_existing_dir(worktree_root, "worktree_root")
    validated_base = _validate_sha(base_sha, "base_sha")

    head_args = ["rev-parse", "HEAD"]
    head_res = _run_git(runner, head_args, cwd=resolved_wt)
    if head_res.returncode != 0 or not (head_res.stdout or "").strip():
        raise RuntimeError(_format_git_error(head_args, head_res))
    head_sha = head_res.stdout.strip()

    branch_args = ["rev-parse", "--abbrev-ref", "HEAD"]
    branch_res = _run_git(runner, branch_args, cwd=resolved_wt)
    if branch_res.returncode != 0 or not (branch_res.stdout or "").strip():
        raise RuntimeError(_format_git_error(branch_args, branch_res))
    branch = branch_res.stdout.strip()

    names_args = ["diff", "--name-only", f"{validated_base}..HEAD"]
    names_res = _run_git(runner, names_args, cwd=resolved_wt)
    if names_res.returncode != 0:
        raise RuntimeError(_format_git_error(names_args, names_res))
    changed_set: set[str] = set()
    for line in (names_res.stdout or "").splitlines():
        norm = _normalize_safe_rel_path(line)
        if norm is not None:
            changed_set.add(norm)

    stat_args = ["diff", "--stat", f"{validated_base}..HEAD"]
    stat_res = _run_git(runner, stat_args, cwd=resolved_wt)
    if stat_res.returncode != 0:
        raise RuntimeError(_format_git_error(stat_args, stat_res))
    diff_stat = (stat_res.stdout or "").strip()

    return {
        "head_sha": head_sha,
        "branch": branch,
        "changed_files": tuple(sorted(changed_set)),
        "diff_stat": diff_stat,
    }
