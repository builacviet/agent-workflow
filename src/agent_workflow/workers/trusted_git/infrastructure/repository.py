"""Layer: Infrastructure
Responsibility: Run bounded Git commands and validate independent snapshots.
Dependencies: Standard library, canonical errors/budget and worker-local adapters.
"""

from __future__ import annotations

import base64
import os
import stat
import subprocess
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, TypedDict

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.budget import check_deadline, operation_timeout
from agent_workflow.workers.trusted_git.application.contracts import (
    Change,
    PrepareContext,
)

if TYPE_CHECKING:
    from agent_workflow.workers.trusted_git.infrastructure.app_auth import GitHubApp


def git_auth(app: GitHubApp, repo: Path, *args: str) -> bytes:
    env = dict(os.environ)
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_0": "Authorization: Basic "
            + base64.b64encode(("x-access-token:" + app.token()).encode()).decode(),
        }
    )
    try:
        result = subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "credential.helper=",
                "-C",
                str(repo),
                *args,
            ],
            env=env,
            capture_output=True,
            check=True,
            timeout=operation_timeout(30),
        ).stdout
        check_deadline()
        return result
    except (OSError, subprocess.SubprocessError):
        raise RuntimeExecutionError("worker Git operation failed") from None


DENIED = {".git", ".secret", ".runtime", ".codex", ".env", "AGENTS.md"}
GENERATED = {".pytest_cache", ".ruff_cache", "__pycache__"}
MAX_BYTES = 10_000_000
WINDOWS_DEVICES = {"con", "prn", "aux", "nul"} | {
    f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10)
}


def is_linked(path: Path) -> bool:
    info = path.lstat()
    return path.is_symlink() or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _safe_snapshot_path(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or "\\" in value
        or ":" in value
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or any(
            part.casefold() == ".git"
            or part.endswith((" ", "."))
            or part.split(".")[0].casefold() in WINDOWS_DEVICES
            for part in path.parts
        )
    ):
        raise RuntimeAdmissionError("unsafe coder path")
    return value


def _is_allowed_runtime_template(path: PurePosixPath) -> bool:
    return (
        len(path.parts) == 2
        and path.parts[0].casefold() == ".runtime"
        and (path.parts[1] == "README.md" or path.parts[1].endswith(".example"))
    )


def safe_path(value: str) -> str:
    _safe_snapshot_path(value)
    path = PurePosixPath(value)
    denied = {name.casefold() for name in DENIED}
    if (
        not _is_allowed_runtime_template(path)
        and any(
            part.casefold() in denied or part.casefold().startswith(".env")
            for part in path.parts
        )
    ) or path.suffix.lower() in {".pem", ".key"}:
        raise RuntimeAdmissionError("unsafe coder path")
    return value


def writable(path: str, prefixes: Sequence[str]) -> bool:
    safe_path(path)
    return any(
        path == prefix or path.startswith(prefix.rstrip("/") + "/")
        for prefix in prefixes
    )


def independent_path(path: Path, *, directory: bool = False) -> None:
    forbidden = (
        "agent_workflow_v2",
        "workflow_console_v2",
        "workflow-console-v2",
    )
    for candidate in (path, path.resolve()):
        directories = candidate.parts if directory else candidate.parts[:-1]
        if any(part.casefold().startswith(forbidden) for part in directories):
            raise RuntimeAdmissionError("v2 paths are forbidden")


def command(
    args: list[str],
    *,
    cwd: Path | None = None,
    input_bytes: bytes | None = None,
    timeout: int = 30,
) -> bytes:
    try:
        result = subprocess.run(
            args,
            cwd=cwd,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            timeout=operation_timeout(timeout),
        ).stdout
        check_deadline()
        return result
    except (OSError, subprocess.SubprocessError):
        raise RuntimeExecutionError("trusted command failed; output withheld") from None


def git(root: Path, *args: str) -> bytes:
    return command(["git", "-c", "core.hooksPath=/dev/null", "-C", str(root), *args])


def snapshot(root: Path, sha: str, destination: Path) -> dict[str, tuple[str, bytes]]:
    baseline = {}
    for entry in git(root, "ls-tree", "-rz", sha).split(b"\0"):
        if not entry:
            continue
        meta, raw_path = entry.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        path = raw_path.decode("utf-8")
        if mode not in {"100644", "100755"} or kind != "blob":
            raise RuntimeAdmissionError("symlinks and submodules are not supported")
        _safe_snapshot_path(path)
        content = git(root, "cat-file", "blob", oid)
        if (
            len(content) + sum(len(item[1]) for item in baseline.values()) > MAX_BYTES
            or len(baseline) >= 2000
        ):
            raise RuntimeAdmissionError("source snapshot limit exceeded")
        target = destination / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        target.chmod(0o777 if mode == "100755" else 0o666)
        for parent in target.parents:
            if parent == destination:
                break
            parent.chmod(0o777)
        baseline[path] = (mode, content)
    return baseline


class SnapshotChange(TypedDict):
    path: str
    content: bytes | None
    mode: str


def changes(
    stage: Path, baseline: dict[str, tuple[str, bytes]], prefixes: Sequence[str]
) -> list[SnapshotChange]:
    files = {}
    for directory, dirs, names in os.walk(stage, followlinks=False):
        for name in list(dirs):
            path = Path(directory) / name
            if is_linked(path):
                raise RuntimeAdmissionError("snapshot contains a linked directory")
            if name in GENERATED:
                dirs.remove(name)
        for name in names:
            path = Path(directory) / name
            relative = path.relative_to(stage).as_posix()
            info = path.lstat()
            if (
                is_linked(path)
                or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > MAX_BYTES
            ):
                raise RuntimeAdmissionError("snapshot contains unsafe file")
            # Mode is preserved from Git for existing files; additions are ordinary files.
            mode = baseline.get(relative, ("100644", b""))[0]
            files[relative] = (mode, path.read_bytes())
            if (
                len(files) > 2000
                or sum(len(item[1]) for item in files.values()) > MAX_BYTES
            ):
                raise RuntimeAdmissionError("snapshot file count exceeded")
    result = []
    for path in sorted(set(files) | set(baseline)):
        if files.get(path) == baseline.get(path):
            continue
        if not writable(path, prefixes):
            raise RuntimeAdmissionError("coder modified a path outside the allowlist")
        result.append(
            {
                "path": path,
                "mode": files.get(path, baseline.get(path))[0],
                "content": files[path][1] if path in files else None,
            }
        )
    if not result:
        raise RuntimeContractError("coder produced no source changes")
    return result


class GitWorkspace:
    def __init__(self, app: GitHubApp, root: Path) -> None:
        self._app, self._root = app, root

    def prepare(self, context: PrepareContext, input_sha: str) -> None:
        repo = self._root / "repo"
        repo.mkdir()
        git(repo, "init")
        git(
            repo,
            "remote",
            "add",
            "origin",
            f"https://github.com/{context.repository}.git",
        )
        git_auth(
            self._app,
            repo,
            "fetch",
            "--no-tags",
            "origin",
            "refs/heads/" + context.branch,
        )
        if git(repo, "rev-parse", "FETCH_HEAD").decode().strip() != input_sha:
            raise RuntimeContractError("remote moved during worker fetch")
        git(repo, "checkout", "-b", context.branch, "FETCH_HEAD")
        source = self._root / "source"
        source.mkdir(mode=0o777)
        source.chmod(0o777)
        snapshot(repo, input_sha, source)

    def read_source_file(self, path: str) -> bytes | None:
        source_root = self._root / "source"
        if not safe_path(path):
            raise RuntimeAdmissionError("unsafe source path")
        target = source_root / path
        if target.is_symlink() or not target.exists():
            return None
        if not target.is_file() or not target.resolve().is_relative_to(
            source_root.resolve()
        ):
            raise RuntimeAdmissionError("unsafe source file")
        return target.read_bytes()

    def collect(self, input_sha: str, paths: tuple[str, ...]) -> tuple[Change, ...]:
        baseline_dir = self._root / "baseline"
        baseline_dir.mkdir()
        baseline = snapshot(self._root / "repo", input_sha, baseline_dir)
        return tuple(
            Change(**entry) for entry in changes(self._root / "source", baseline, paths)
        )

    def stage(self, entries: tuple[Change, ...]) -> None:
        repo = self._root / "repo"
        for entry in entries:
            target = repo / entry.path
            if entry.content is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(entry.content)
        name, email = self._app.identity()
        git(repo, "config", "user.name", name)
        git(repo, "config", "user.email", email)
        # Include ignored additions and handoff files, only at explicit allowlisted paths.
        git(repo, "add", "--force", "--all", "--", *[entry.path for entry in entries])
        for entry in entries:
            if entry.content is None:
                if git(repo, "ls-files", "--", entry.path).strip():
                    raise RuntimeContractError("deleted path remains staged")
            elif git(repo, "show", ":" + entry.path) != entry.content:
                raise RuntimeContractError(
                    "staged content differs from tested source/handoff"
                )

    def commit(self, task_id: str) -> str:
        repo = self._root / "repo"
        git(
            repo,
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            task_id + ": worker implementation",
        )
        return git(repo, "rev-parse", "HEAD").decode().strip()

    def push(self, branch: str) -> None:
        git_auth(
            self._app,
            self._root / "repo",
            "push",
            "origin",
            "HEAD:refs/heads/" + branch,
        )
