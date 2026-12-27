"""Layer: Infrastructure
Responsibility: Run bounded Git commands and validate independent snapshots.
Dependencies: Standard library, canonical errors/budget and worker-local adapters.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import stat
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, TypedDict

from agent_workflow.contracts.budget import check_deadline, operation_timeout
from agent_workflow.contracts.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.workers.trusted_git.application.contracts import (
    Change,
    PrepareContext,
)

if TYPE_CHECKING:
    from agent_workflow.workers.trusted_git.infrastructure.app_auth import GitHubApp


def git_auth(
    app: GitHubApp,
    repo: Path,
    *args: str,
    extra_config: Sequence[str] = (),
) -> bytes:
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
    config_args: list[str] = []
    for item in extra_config:
        config_args.extend(["-c", item])
    try:
        result = subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "credential.helper=",
                *config_args,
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


_DEFAULT_GIT = git
DEFAULT_CACHE_DIR = Path("/run/wfc-git-cache")


def _git_batch_blobs(root: Path, oids: Sequence[str]) -> dict[str, bytes]:
    if not oids:
        return {}
    unique_oids = list(dict.fromkeys(oids))
    raw = command(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-C",
            str(root),
            "cat-file",
            "--batch",
        ],
        input_bytes=("\n".join(unique_oids) + "\n").encode("ascii"),
    )
    blobs: dict[str, bytes] = {}
    pos = 0
    total = len(raw)
    for expected_oid in unique_oids:
        newline = raw.find(b"\n", pos)
        if newline == -1:
            raise RuntimeExecutionError("truncated git cat-file --batch header")
        header = raw[pos:newline].decode("ascii", errors="replace").split()
        pos = newline + 1
        if len(header) != 3 or header[0] != expected_oid or header[1] != "blob":
            raise RuntimeExecutionError("unexpected git cat-file --batch object")
        size = int(header[2])
        end = pos + size
        if end > total:
            raise RuntimeExecutionError("truncated git cat-file --batch blob")
        blobs[expected_oid] = raw[pos:end]
        pos = end + 1 if end < total and raw[end : end + 1] == b"\n" else end
    return blobs


def snapshot(root: Path, sha: str, destination: Path) -> dict[str, tuple[str, bytes]]:
    entries: list[tuple[str, str, str]] = []
    for entry in git(root, "ls-tree", "-rz", sha).split(b"\0"):
        if not entry:
            continue
        meta, raw_path = entry.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        path = raw_path.decode("utf-8")
        if mode not in {"100644", "100755"} or kind != "blob":
            raise RuntimeAdmissionError("symlinks and submodules are not supported")
        _safe_snapshot_path(path)
        if len(entries) >= 2000:
            raise RuntimeAdmissionError("source snapshot limit exceeded")
        entries.append((path, mode, oid))

    use_batch = git is _DEFAULT_GIT
    batched = (
        _git_batch_blobs(root, [oid for _, _, oid in entries]) if use_batch else {}
    )
    baseline: dict[str, tuple[str, bytes]] = {}
    total_bytes = 0
    chmodded_dirs: set[Path] = set()
    for path, mode, oid in entries:
        content = batched[oid] if use_batch else git(root, "cat-file", "blob", oid)
        total_bytes += len(content)
        if total_bytes > MAX_BYTES:
            raise RuntimeAdmissionError("source snapshot limit exceeded")
        target = destination / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        target.chmod(0o777 if mode == "100755" else 0o666)
        for parent in target.parents:
            if parent == destination or parent in chmodded_dirs:
                break
            parent.chmod(0o777)
            chmodded_dirs.add(parent)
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


def _record_ms(timings: dict[str, float], key: str, started: float) -> None:
    timings[key] = round((time.monotonic() - started) * 1000, 1)


def _is_reusable_cache(
    cache_repo: Path, meta_path: Path, context: PrepareContext
) -> bool:
    if meta_path.is_symlink() or cache_repo.is_symlink():
        raise RuntimeAdmissionError("unsafe git cache")
    if not (cache_repo.is_dir() and meta_path.is_file()):
        return False
    if is_linked(meta_path) or is_linked(cache_repo):
        raise RuntimeAdmissionError("unsafe git cache")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    expected_meta = {
        "repository": context.repository,
        "branch": context.branch,
        "base_sha": context.base_sha,
    }
    if meta != expected_meta:
        return False
    safe_cfg = f"safe.directory={cache_repo}"
    try:
        is_bare = (
            git(cache_repo, "-c", safe_cfg, "rev-parse", "--is-bare-repository")
            .decode()
            .strip()
        )
        remote_url = (
            git(cache_repo, "-c", safe_cfg, "remote", "get-url", "origin")
            .decode()
            .strip()
        )
    except RuntimeExecutionError:
        return False
    return (
        is_bare == "true"
        and remote_url == f"https://github.com/{context.repository}.git"
    )


def _clear_cache(cache_repo: Path, meta_path: Path) -> None:
    if meta_path.exists() or meta_path.is_symlink():
        if is_linked(meta_path) or meta_path.is_dir():
            raise RuntimeAdmissionError("unsafe git cache metadata")
        meta_path.unlink()
    if cache_repo.exists() or cache_repo.is_symlink():
        if is_linked(cache_repo) or not cache_repo.is_dir():
            raise RuntimeAdmissionError("unsafe git cache repository")
        shutil.rmtree(cache_repo)


def _reset_workspace_dir(path: Path) -> None:
    """Safely remove a leftover non-symlink directory before retry mkdir()."""
    if path.is_symlink():
        raise RuntimeAdmissionError("symlink workspace path not allowed")
    if path.exists():
        shutil.rmtree(path)


class GitWorkspace:
    def __init__(
        self, app: GitHubApp, root: Path, cache_dir: Path | None = None
    ) -> None:
        self._app, self._root, self._cache_dir = app, root, cache_dir
        self.last_timings: dict[str, float] = {}
        self.last_cache_hit: bool | None = None

    def _resolve_cache_dir(self) -> Path | None:
        if self._cache_dir is not None:
            return self._cache_dir
        if DEFAULT_CACHE_DIR.exists() or DEFAULT_CACHE_DIR.is_symlink():
            return DEFAULT_CACHE_DIR
        return None

    def _prepare_with_cache(
        self, cache_dir: Path, context: PrepareContext, input_sha: str, repo: Path
    ) -> None:
        if is_linked(cache_dir) or not cache_dir.is_dir():
            raise RuntimeAdmissionError("unsafe git cache directory")
        cache_repo = cache_dir / "repo.git"
        meta_path = cache_dir / "meta.json"
        safe_cfg = f"safe.directory={cache_repo}"
        remote_url = f"https://github.com/{context.repository}.git"
        refspec = f"+refs/heads/{context.branch}:refs/heads/{context.branch}"

        t_fetch = time.monotonic()
        reusable = _is_reusable_cache(cache_repo, meta_path, context)
        self.last_cache_hit = reusable
        if reusable:
            git_auth(
                self._app,
                cache_repo,
                "fetch",
                "--no-tags",
                "--prune",
                "origin",
                refspec,
                extra_config=(safe_cfg,),
            )
        else:
            _clear_cache(cache_repo, meta_path)
            cache_repo.mkdir(mode=0o777)
            cache_repo.chmod(0o777)
            git(cache_repo, "-c", safe_cfg, "init", "--bare")
            git(cache_repo, "-c", safe_cfg, "remote", "add", "origin", remote_url)
            git_auth(
                self._app,
                cache_repo,
                "fetch",
                "--no-tags",
                "origin",
                refspec,
                extra_config=(safe_cfg,),
            )
            meta_path.write_text(
                json.dumps(
                    {
                        "repository": context.repository,
                        "branch": context.branch,
                        "base_sha": context.base_sha,
                    }
                ),
                encoding="utf-8",
            )
        if (
            git(cache_repo, "-c", safe_cfg, "rev-parse", f"refs/heads/{context.branch}")
            .decode()
            .strip()
            != input_sha
        ):
            raise RuntimeContractError("remote moved during worker fetch")
        _record_ms(self.last_timings, "fetch_ms", t_fetch)

        t_checkout = time.monotonic()
        repo.mkdir()
        git(repo, "init")
        git(repo, "remote", "add", "origin", remote_url)
        git(
            repo,
            "-c",
            safe_cfg,
            "fetch",
            "--no-tags",
            str(cache_repo),
            f"refs/heads/{context.branch}:refs/remotes/origin/{context.branch}",
        )
        if git(repo, "rev-parse", "FETCH_HEAD").decode().strip() != input_sha:
            raise RuntimeContractError("cached fetch mismatch")
        git(repo, "checkout", "-b", context.branch, "FETCH_HEAD")
        _record_ms(self.last_timings, "checkout_ms", t_checkout)

    def prepare(self, context: PrepareContext, input_sha: str) -> None:
        self.last_timings = {}
        self.last_cache_hit = False
        repo = self._root / "repo"
        source = self._root / "source"
        _reset_workspace_dir(repo)
        _reset_workspace_dir(source)
        cache_dir = self._resolve_cache_dir()
        if cache_dir is not None:
            self._prepare_with_cache(cache_dir, context, input_sha, repo)
        else:
            t_fetch = time.monotonic()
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
            _record_ms(self.last_timings, "fetch_ms", t_fetch)

            t_checkout = time.monotonic()
            git(repo, "checkout", "-b", context.branch, "FETCH_HEAD")
            _record_ms(self.last_timings, "checkout_ms", t_checkout)

        t_snapshot = time.monotonic()
        source.mkdir(mode=0o777)
        source.chmod(0o777)
        snapshot(repo, input_sha, source)
        _record_ms(self.last_timings, "snapshot_ms", t_snapshot)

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
        self.last_timings = {}
        t_baseline = time.monotonic()
        baseline_dir = self._root / "baseline"
        _reset_workspace_dir(baseline_dir)
        baseline_dir.mkdir()
        baseline = snapshot(self._root / "repo", input_sha, baseline_dir)
        _record_ms(self.last_timings, "baseline_snapshot_ms", t_baseline)

        t_diff = time.monotonic()
        result = tuple(
            Change(**entry) for entry in changes(self._root / "source", baseline, paths)
        )
        _record_ms(self.last_timings, "diff_ms", t_diff)
        return result

    def stage(self, entries: tuple[Change, ...]) -> None:
        t_stage = time.monotonic()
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
        _record_ms(self.last_timings, "stage_ms", t_stage)

    def commit(self, task_id: str) -> str:
        t_commit = time.monotonic()
        repo = self._root / "repo"
        staged_tree = git(repo, "write-tree").decode().strip()
        head_tree = git(repo, "rev-parse", "HEAD^{tree}").decode().strip()
        if staged_tree == head_tree and not git(repo, "status", "--porcelain").strip():
            sha = git(repo, "rev-parse", "HEAD").decode().strip()
            _record_ms(self.last_timings, "commit_ms", t_commit)
            return sha
        git(
            repo,
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            task_id + ": worker implementation",
        )
        sha = git(repo, "rev-parse", "HEAD").decode().strip()
        _record_ms(self.last_timings, "commit_ms", t_commit)
        return sha

    def push(self, branch: str) -> None:
        t_push = time.monotonic()
        git_auth(
            self._app,
            self._root / "repo",
            "push",
            "origin",
            "HEAD:refs/heads/" + branch,
        )
        _record_ms(self.last_timings, "push_ms", t_push)

    def remote_head(self, branch: str) -> str | None:
        """Query remote branch tip via git ls-remote for publish reconciliation."""
        raw = git_auth(
            self._app,
            self._root / "repo",
            "ls-remote",
            "--heads",
            "origin",
            "refs/heads/" + branch,
        ).decode("utf-8", errors="replace")
        for line in raw.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == f"refs/heads/{branch}":
                return parts[0].strip()
        return None

    def matches_staged_tree(self, remote_sha: str) -> bool:
        """Return True iff remote_sha's tree equals the currently staged index tree."""
        repo = self._root / "repo"
        git_auth(self._app, repo, "fetch", "--depth=1", "origin", remote_sha)
        staged_tree = git(repo, "write-tree").decode().strip()
        remote_tree = git(repo, "rev-parse", f"{remote_sha}^{{tree}}").decode().strip()
        return bool(staged_tree) and staged_tree == remote_tree
