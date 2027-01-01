"""Layer: Infrastructure
Responsibility: Build deterministic Review Evidence Bundles from local Git and persisted CI state.
Dependencies: Application review bundle contracts, Domain SHA and protected-path policy,
subprocess Git and filesystem.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from agent_workflow.application.exceptions import (
    ApplicationError,
    CorruptedPersistenceDataError,
    InvalidApplicationRequestError,
)
from agent_workflow.application.review.bundle import (
    DEFAULT_MAX_DIFF_CHARS,
    AuthorizationEvidence,
    CiDigest,
    DeterministicChecks,
    ICiDigestReader,
    ReviewBundle,
    ReviewBundleDiff,
    ReviewBundleTask,
    StagedReviewBundle,
)
from agent_workflow.application.review.dtos import ReviewEvent
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.domain.protected_paths import (
    PROTECTED_EXACT_PATHS as PROTECTED_EXACT_PATHS,
)
from agent_workflow.domain.protected_paths import (
    PROTECTED_PREFIXES as PROTECTED_PREFIXES,
)
from agent_workflow.domain.protected_paths import (
    find_protected_paths,
    is_protected_path,
    normalize_repo_path,
)
from agent_workflow.domain.workflow_identity import validate_sha

_ATTEMPT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

# Task DB event actions that record an Owner/TL authorization of the task contract.
_AUTHORIZATION_EVENT_ACTIONS = frozenset(
    {"TASK_AUTHORIZED", "TASK_QUEUED", "LOCAL_AUTHORIZATION"}
)


def _normalize_repo_path(path: str) -> str:
    return normalize_repo_path(path)


def _matches_allowed_path(path: str, allowed_pattern: str) -> bool:
    normalized_path = _normalize_repo_path(path)
    pattern = _normalize_repo_path(allowed_pattern)
    if not pattern:
        return False
    if pattern.endswith("/**"):
        prefix = pattern[:-3].rstrip("/")
        return normalized_path == prefix or normalized_path.startswith(prefix + "/")
    if pattern.endswith("/"):
        return normalized_path.startswith(pattern)
    if any(token in pattern for token in ("*", "?", "[")):
        return fnmatch.fnmatch(normalized_path, pattern)
    return normalized_path == pattern or normalized_path.startswith(pattern + "/")


def compute_deterministic_checks(
    changed_files: Sequence[str],
    allowed_write_paths: Sequence[str],
) -> DeterministicChecks:
    """Compute changed files, scope violations, and protected paths deterministically."""
    normalized_changed = tuple(
        sorted({_normalize_repo_path(p) for p in changed_files if p.strip()})
    )
    violations = tuple(
        path
        for path in normalized_changed
        if not any(
            _matches_allowed_path(path, allowed) for allowed in allowed_write_paths
        )
    )
    protected = tuple(path for path in normalized_changed if is_protected_path(path))
    return DeterministicChecks(
        changed_files=normalized_changed,
        scope_violations=violations,
        protected_paths_touched=protected,
    )


def _assert_not_inside_git_worktree(path: Path) -> None:
    """Reject staging paths located inside any Git repository or worktree."""
    for candidate in (path, *path.parents):
        if (candidate / ".git").exists():
            raise InvalidApplicationRequestError(
                "review bundle staging path must never be inside a Git worktree"
            )


def _validate_stage_path(scratch_root: Path, attempt_id: str) -> tuple[Path, Path]:
    if not isinstance(attempt_id, str) or not _ATTEMPT_ID_RE.fullmatch(attempt_id):
        raise InvalidApplicationRequestError("invalid review attempt_id")
    if not isinstance(scratch_root, Path) or not scratch_root.is_absolute():
        raise InvalidApplicationRequestError("scratch_root must be an absolute path")
    if scratch_root.is_symlink():
        raise InvalidApplicationRequestError("scratch_root must not be a symlink")

    _assert_not_inside_git_worktree(scratch_root)

    reviews_dir = scratch_root / "reviews"
    attempt_dir = reviews_dir / attempt_id
    bundle_path = attempt_dir / "review_bundle.json"

    for candidate in (reviews_dir, attempt_dir, bundle_path):
        if candidate.is_symlink():
            raise InvalidApplicationRequestError(
                "symlinks are forbidden in review bundle staging path"
            )

    scratch_root.mkdir(parents=True, exist_ok=True)
    scratch_real = scratch_root.resolve(strict=True)
    _assert_not_inside_git_worktree(scratch_real)

    expected_real = scratch_real / "reviews" / attempt_id / "review_bundle.json"
    resolved_target = bundle_path.resolve(strict=False)
    if (
        not resolved_target.is_relative_to(scratch_real)
        or resolved_target != expected_real
    ):
        raise InvalidApplicationRequestError(
            "review bundle staging path escaped scratch_root"
        )
    return attempt_dir, bundle_path


def _run_git(repo_path: Path, args: Sequence[str]) -> str:
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo_path), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as exc:
        raise ApplicationError(f"git command execution failed: {exc}") from None
    if completed.returncode != 0:
        raise ApplicationError(
            f"git {' '.join(args)} failed (exit {completed.returncode})"
        )
    return completed.stdout


def _verify_commit_exists(
    repo_path: Path, sha: str, *, branch: str | None = None
) -> None:
    validate_sha(sha)
    try:
        _run_git(repo_path, ["cat-file", "-e", f"{sha}^{{commit}}"])
    except ApplicationError:
        fetch_target = (
            branch.strip() if isinstance(branch, str) and branch.strip() else sha
        )
        try:
            _run_git(repo_path, ["fetch", "origin", fetch_target])
        except ApplicationError:
            if fetch_target != sha:
                try:
                    _run_git(repo_path, ["fetch", "origin", sha])
                except ApplicationError:
                    pass
        _run_git(repo_path, ["cat-file", "-e", f"{sha}^{{commit}}"])


def _extract_task_metadata(
    spec_json: str,
) -> tuple[str, tuple[str, ...], str, tuple[str, ...]]:
    try:
        data = json.loads(spec_json)
    except (TypeError, ValueError):
        raise CorruptedPersistenceDataError("invalid task spec_json") from None
    if not isinstance(data, Mapping):
        raise CorruptedPersistenceDataError("invalid task spec_json")

    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        raise CorruptedPersistenceDataError("task spec_json missing title")

    raw_ac = data.get("acceptance_criteria", ())
    if not isinstance(raw_ac, list | tuple) or any(
        not isinstance(item, str) for item in raw_ac
    ):
        raise CorruptedPersistenceDataError(
            "task spec_json has invalid acceptance_criteria"
        )

    dod = data.get("definition_of_done", "")
    if not isinstance(dod, str):
        raise CorruptedPersistenceDataError(
            "task spec_json has invalid definition_of_done"
        )

    raw_allowed = data.get("allowed_write_paths")
    if raw_allowed is None:
        raw_allowed = data.get("write_paths")
    if raw_allowed is None:
        allowed: tuple[str, ...] = ()
    else:
        if not isinstance(raw_allowed, list | tuple) or any(
            not isinstance(item, str) for item in raw_allowed
        ):
            raise CorruptedPersistenceDataError(
                "task spec_json has invalid allowed_write_paths"
            )
        allowed = tuple(raw_allowed)

    return title, tuple(raw_ac), dod, allowed


def _latest_authorization_timestamp(events: Sequence[ReviewEvent]) -> float | None:
    timestamps = [
        event.timestamp
        for event in events
        if event.action in _AUTHORIZATION_EVENT_ACTIONS
        and type(event.timestamp) in (int, float)
    ]
    return float(max(timestamps)) if timestamps else None


def _explicit_allow_flag(spec_json: str) -> bool | None:
    """Return a persisted allow_protected_paths flag when present; reject non-bools."""
    try:
        data = json.loads(spec_json)
    except (TypeError, ValueError):
        raise CorruptedPersistenceDataError("invalid task spec_json") from None
    if not isinstance(data, Mapping) or "allow_protected_paths" not in data:
        return None
    flag = data["allow_protected_paths"]
    if type(flag) is not bool:
        raise CorruptedPersistenceDataError(
            "task spec_json has invalid allow_protected_paths"
        )
    return flag


def compute_authorization_evidence(
    *,
    spec_json: str,
    persisted_write_paths: Sequence[str],
    events: Sequence[ReviewEvent],
    protected_paths_touched: Sequence[str],
) -> AuthorizationEvidence:
    """Derive read-only protected-path authorization strictly from the Task DB record.

    Task create/update/resume use cases only persist protected entries in
    allowed_write_paths with explicit Owner approval (allow_protected_paths=True),
    so persisted protected entries plus a recorded authorization event constitute
    the approval. Fails closed (no approval) when the authorization event is
    absent, the persisted flag is false, or no protected path was persisted.
    """
    authorized_at = _latest_authorization_timestamp(events)
    explicit_flag = _explicit_allow_flag(spec_json)
    approved = tuple(sorted(set(find_protected_paths(persisted_write_paths))))
    allow = authorized_at is not None and bool(approved) and explicit_flag is not False
    if not allow:
        return AuthorizationEvidence(
            allow_protected_paths=False,
            approved_protected_paths=(),
            authorized_at=authorized_at,
            unapproved_protected_paths_touched=tuple(protected_paths_touched),
        )
    unapproved = tuple(
        path
        for path in protected_paths_touched
        if not any(_matches_allowed_path(path, pattern) for pattern in approved)
    )
    return AuthorizationEvidence(
        allow_protected_paths=True,
        approved_protected_paths=approved,
        authorized_at=authorized_at,
        unapproved_protected_paths_touched=unapproved,
    )


class LocalReviewBundleBuilder:
    """Build deterministic ReviewBundle JSON from host Git checkout and stage under scratch."""

    def __init__(
        self,
        *,
        scratch_root: Path,
        repo_path: Path,
        ci_digest_reader: ICiDigestReader | None = None,
        allowed_write_paths_by_task: Mapping[str, tuple[str, ...]] | None = None,
        max_diff_chars: int = DEFAULT_MAX_DIFF_CHARS,
    ) -> None:
        if type(max_diff_chars) is not int or max_diff_chars <= 0:
            raise InvalidApplicationRequestError(
                "max_diff_chars must be a positive integer"
            )
        self._scratch_root = scratch_root
        self._repo_path = repo_path
        self._ci_digest_reader = ci_digest_reader
        self._allowed_write_paths_by_task = (
            dict(allowed_write_paths_by_task) if allowed_write_paths_by_task else {}
        )
        self._max_diff_chars = max_diff_chars

    def build_and_stage(
        self,
        *,
        attempt_id: str,
        context: GetReviewContextOutput,
        head_sha: str,
        review_round: int,
    ) -> StagedReviewBundle:
        task = context.task
        validate_sha(task.base_sha)
        validate_sha(head_sha)
        if context.previous_reviewed_sha is not None:
            validate_sha(context.previous_reviewed_sha)

        attempt_dir, bundle_path = _validate_stage_path(self._scratch_root, attempt_id)

        _verify_commit_exists(self._repo_path, task.base_sha)
        _verify_commit_exists(self._repo_path, head_sha, branch=task.branch)
        if context.previous_reviewed_sha is not None:
            _verify_commit_exists(self._repo_path, context.previous_reviewed_sha)

        title, acceptance_criteria, definition_of_done, metadata_write_paths = (
            _extract_task_metadata(task.spec_json)
        )
        allowed_write_paths = self._allowed_write_paths_by_task.get(
            task.task_id, metadata_write_paths
        )

        changed_raw = _run_git(
            self._repo_path,
            ["diff", "--name-only", f"{task.base_sha}..{head_sha}"],
        )
        changed_files = [line for line in changed_raw.splitlines() if line.strip()]
        deterministic_checks = compute_deterministic_checks(
            changed_files, allowed_write_paths
        )

        incremental = context.previous_reviewed_sha is not None
        diff_base_sha = (
            context.previous_reviewed_sha
            if context.previous_reviewed_sha is not None
            else task.base_sha
        )
        raw_diff = _run_git(
            self._repo_path,
            ["diff", f"{diff_base_sha}..{head_sha}"],
        )
        truncated = len(raw_diff) > self._max_diff_chars
        bounded_diff = raw_diff[: self._max_diff_chars] if truncated else raw_diff

        ci_digest: CiDigest | None = None
        if self._ci_digest_reader is not None:
            ci_digest = self._ci_digest_reader.read(task.task_id, head_sha)

        # Authorization evidence uses only the persisted Task DB record, never the
        # configured override map, handoff text, PR comments, or diff contents.
        authorization_evidence = compute_authorization_evidence(
            spec_json=task.spec_json,
            persisted_write_paths=metadata_write_paths,
            events=context.events,
            protected_paths_touched=deterministic_checks.protected_paths_touched,
        )

        bundle = ReviewBundle(
            task=ReviewBundleTask(
                task_id=task.task_id,
                title=title,
                repository=task.repository,
                branch=task.branch,
                base_sha=task.base_sha,
                current_head_sha=head_sha,
                acceptance_criteria=acceptance_criteria,
                definition_of_done=definition_of_done,
                allowed_write_paths=tuple(allowed_write_paths),
                review_round=review_round,
                rounds_remaining=context.rounds_remaining,
                previous_reviewed_sha=context.previous_reviewed_sha,
                previous_reviews=context.previous_reviews,
            ),
            deterministic_checks=deterministic_checks,
            ci_digest=ci_digest,
            diff=ReviewBundleDiff(
                base_sha=diff_base_sha,
                head_sha=head_sha,
                incremental=incremental,
                content=bounded_diff,
                truncated=truncated,
            ),
            authorization_evidence=authorization_evidence,
        )

        # Re-check staging path safety immediately before writing.
        attempt_dir.mkdir(parents=True, exist_ok=True)
        if attempt_dir.is_symlink() or bundle_path.is_symlink():
            raise InvalidApplicationRequestError(
                "symlinks are forbidden in review bundle staging path"
            )
        tmp_path = attempt_dir / ".review_bundle.json.tmp"
        if tmp_path.is_symlink():
            raise InvalidApplicationRequestError(
                "symlinks are forbidden in review bundle staging path"
            )
        tmp_path.write_text(bundle.to_json(), encoding="utf-8")
        os.replace(tmp_path, bundle_path)

        return StagedReviewBundle(
            attempt_id=attempt_id,
            bundle_path=bundle_path,
            bundle=bundle,
        )
