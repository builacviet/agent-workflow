"""Unit tests for SH-03-3 Auto-Worktree Prepare & Auto PR Handoff Builder."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agent_workflow.application.runtime.worktree_handoff import (
    PR_HANDOFF_FOOTER,
    PrHandoffDraft,
    PrHandoffRequest,
    WorktreeLease,
    WorktreeRequest,
    build_pr_handoff_body,
)
from agent_workflow.infrastructure.runtime import worktree_manager as wm_mod
from agent_workflow.infrastructure.runtime.worktree_manager import (
    GitWorktreeManager,
    collect_git_handoff_metadata,
)
from agent_workflow.interfaces.cli import worktree_handoff as cli_mod

BASE_SHA = "a6aff7ce4f2399eb931a3bf52c2ca21450adeb95"
HEAD_SHA = "11223344556677889900aabbccddeeff00112233"


def _completed(
    args: list[str],
    *,
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=args,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


# ---------------------------------------------------------------------------
# Application DTO & PR body builder tests
# ---------------------------------------------------------------------------


def test_worktree_request_validation(tmp_path: Path) -> None:
    req = WorktreeRequest(
        repo_root=tmp_path,
        worktrees_root=tmp_path / "wts",
        task_id="SH-03-3",
        branch="codex/sh-03-3-auto-handoff",
        base_sha=BASE_SHA,
        slug="sh-03-3-auto-handoff",
    )
    assert req.task_id == "SH-03-3"

    with pytest.raises(ValueError):
        WorktreeRequest(
            repo_root=tmp_path,
            worktrees_root=tmp_path / "wts",
            task_id="SH-03-3",
            branch="-bad-branch",
            base_sha=BASE_SHA,
        )

    with pytest.raises(ValueError):
        WorktreeRequest(
            repo_root=tmp_path,
            worktrees_root=tmp_path / "wts",
            task_id="SH-03-3",
            branch="codex/bad..branch",
            base_sha=BASE_SHA,
        )

    with pytest.raises(ValueError):
        WorktreeRequest(
            repo_root=tmp_path,
            worktrees_root=tmp_path / "wts",
            task_id="SH-03-3",
            branch="codex/ok",
            base_sha="not-a-sha",
        )

    with pytest.raises(ValueError):
        WorktreeRequest(
            repo_root=tmp_path,
            worktrees_root=tmp_path / "wts",
            task_id="SH-03-3",
            branch="codex/ok",
            base_sha=BASE_SHA,
            slug="../escape",
        )


def test_worktree_lease_serialization(tmp_path: Path) -> None:
    lease = WorktreeLease(
        task_id="SH-03-3",
        branch="codex/sh-03-3-auto-handoff",
        base_sha=BASE_SHA,
        worktree_path=tmp_path / "sh-03-3",
        created=True,
    )
    data = lease.to_dict()
    assert data["task_id"] == "SH-03-3"
    assert data["created"] is True
    assert json.loads(lease.to_json()) == data


def test_pr_handoff_request_validation() -> None:
    with pytest.raises(ValueError):
        PrHandoffRequest(
            task_id="SH-03-3",
            title="Auto Handoff",
            branch="codex/sh-03-3",
            base_sha=BASE_SHA,
            head_sha=HEAD_SHA,
            changed_files=("../escape.py",),
        )

    with pytest.raises(ValueError):
        PrHandoffRequest(
            task_id="SH-03-3",
            title="Auto Handoff",
            branch="codex/sh-03-3",
            base_sha=BASE_SHA,
            head_sha=HEAD_SHA,
            changed_files=("src/a.py",),
            max_body_chars=0,
        )


def test_build_pr_handoff_body_grouping_and_title_prefix() -> None:
    req = PrHandoffRequest(
        task_id="SH-03-3",
        title="Auto-Worktree Prepare & PR Handoff Builder",
        branch="codex/sh-03-3-auto-handoff",
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        changed_files=(
            "tests/test_worktree_handoff.py",
            "README.md",
            "docs/handoff.md",
            "src/agent_workflow/application/runtime/worktree_handoff.py",
            "src/agent_workflow/interfaces/cli/worktree_handoff.py",
        ),
        diff_stat=" 5 files changed, 200 insertions(+)",
        acceptance_criteria=(
            "Worktree prepare fails closed on dirty dirs",
            "- [ ] PR body enforces 6000 char cap",
        ),
        verify_passed=True,
        verify_summary="PASS (2 test file(s)): 12 passed in 0.40s",
        tests_run=(
            "tests/test_architecture_policy.py",
            "tests/test_worktree_handoff.py",
        ),
    )

    draft = build_pr_handoff_body(req)
    assert isinstance(draft, PrHandoffDraft)
    assert draft.title == "SH-03-3: Auto-Worktree Prepare & PR Handoff Builder"
    assert len(draft.body) <= 6000
    assert "## Metadata" in draft.body
    assert f"`{BASE_SHA}`" in draft.body
    assert f"`{HEAD_SHA}`" in draft.body
    assert "### `src/`" in draft.body
    assert "### `tests/`" in draft.body
    assert "### `docs/`" in draft.body
    assert "### `other`" in draft.body
    assert "## Diff Stat" in draft.body
    assert "## Verification" in draft.body
    assert "`PASS`" in draft.body
    assert "## Acceptance Criteria" in draft.body
    assert "- [ ] Worktree prepare fails closed on dirty dirs" in draft.body
    assert "- [ ] PR body enforces 6000 char cap" in draft.body
    assert draft.body.endswith(PR_HANDOFF_FOOTER)

    # Already-prefixed title should not be duplicated.
    prefixed_req = PrHandoffRequest(
        task_id="SH-03-3",
        title="SH-03-3: Already Prefixed",
        branch="codex/sh-03-3-auto-handoff",
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        changed_files=("src/a.py",),
    )
    prefixed_draft = build_pr_handoff_body(prefixed_req)
    assert prefixed_draft.title == "SH-03-3: Already Prefixed"
    assert json.loads(prefixed_draft.to_json()) == prefixed_draft.to_dict()


def test_build_pr_handoff_body_strict_max_chars_cap() -> None:
    huge_diff = "\n".join(
        f"src/file_{idx:03d}.py | 10 ++++++++++" for idx in range(500)
    )
    req = PrHandoffRequest(
        task_id="SH-03-3",
        title="Huge diff handoff",
        branch="codex/sh-03-3-auto-handoff",
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        changed_files=tuple(f"src/file_{idx:03d}.py" for idx in range(200)),
        diff_stat=huge_diff,
        max_body_chars=6000,
    )
    draft = build_pr_handoff_body(req)
    assert len(draft.body) <= 6000
    assert "...[truncated]" in draft.body
    assert draft.body.endswith(PR_HANDOFF_FOOTER)

    # Also test a tighter custom cap.
    tight_req = PrHandoffRequest(
        task_id="SH-03-3",
        title="Tight cap",
        branch="codex/sh-03-3-auto-handoff",
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        changed_files=("src/a.py",),
        diff_stat="x" * 1000,
        max_body_chars=250,
    )
    tight_draft = build_pr_handoff_body(tight_req)
    assert len(tight_draft.body) <= 250
    assert "...[truncated]" in tight_draft.body
    assert tight_draft.body.endswith(PR_HANDOFF_FOOTER)


# ---------------------------------------------------------------------------
# Infrastructure GitWorktreeManager & metadata collector tests
# ---------------------------------------------------------------------------


def test_git_worktree_manager_prepare_creates_new(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    worktrees_root = tmp_path / "worktrees"
    repo_root.mkdir()
    worktrees_root.mkdir()

    calls: list[list[str]] = []

    def fake_runner(
        args: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        calls.append(list(args))
        if args[:3] == ["git", "rev-parse", "--verify"]:
            return _completed(args, stdout=f"{BASE_SHA}\n")
        if args[:3] == ["git", "worktree", "add"]:
            return _completed(args)
        raise AssertionError(f"Unexpected git command: {args}")

    manager = GitWorktreeManager(runner=fake_runner)
    req = WorktreeRequest(
        repo_root=repo_root,
        worktrees_root=worktrees_root,
        task_id="SH-03-3",
        branch="codex/sh-03-3-auto-handoff",
        base_sha=BASE_SHA[:10],
        slug="sh-03-3-auto-handoff",
    )
    lease = manager.prepare(req)
    assert lease.created is True
    assert lease.base_sha == BASE_SHA
    assert lease.worktree_path == (worktrees_root / "sh-03-3-auto-handoff").resolve()
    assert calls[0] == ["git", "rev-parse", "--verify", f"{BASE_SHA[:10]}^{{commit}}"]
    assert calls[1] == [
        "git",
        "worktree",
        "add",
        "-b",
        "codex/sh-03-3-auto-handoff",
        str(lease.worktree_path),
        BASE_SHA,
    ]


def test_git_worktree_manager_prepare_reuses_clean_existing(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    worktrees_root = tmp_path / "worktrees"
    existing = worktrees_root / "sh-03-3"
    repo_root.mkdir()
    existing.mkdir(parents=True)

    def fake_runner(
        args: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        if args[:3] == ["git", "rev-parse", "--verify"]:
            return _completed(args, stdout=f"{BASE_SHA}\n")
        if args[:3] == ["git", "status", "--porcelain"]:
            return _completed(args, stdout="")
        if args[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _completed(args, stdout="codex/sh-03-3-auto-handoff\n")
        if args[:3] == ["git", "rev-parse", "HEAD"]:
            return _completed(args, stdout=f"{BASE_SHA}\n")
        raise AssertionError(f"Unexpected git command: {args}")

    manager = GitWorktreeManager(runner=fake_runner)
    req = WorktreeRequest(
        repo_root=repo_root,
        worktrees_root=worktrees_root,
        task_id="SH-03-3",
        branch="codex/sh-03-3-auto-handoff",
        base_sha=BASE_SHA,
    )
    lease = manager.prepare(req)
    assert lease.created is False
    assert lease.worktree_path == existing.resolve()


@pytest.mark.parametrize(
    ("status_out", "branch_out", "head_out", "err_fragment"),
    [
        (" M src/foo.py\n", "codex/sh-03-3\n", f"{BASE_SHA}\n", "dirty"),
        ("", "codex/other-branch\n", f"{BASE_SHA}\n", "branch"),
        ("", "codex/sh-03-3\n", f"{HEAD_SHA}\n", "HEAD"),
    ],
)
def test_git_worktree_manager_prepare_fails_closed_on_mismatched_existing(
    tmp_path: Path,
    status_out: str,
    branch_out: str,
    head_out: str,
    err_fragment: str,
) -> None:
    repo_root = tmp_path / "repo"
    worktrees_root = tmp_path / "worktrees"
    existing = worktrees_root / "sh-03-3"
    repo_root.mkdir()
    existing.mkdir(parents=True)

    def fake_runner(
        args: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        if args[:3] == ["git", "rev-parse", "--verify"]:
            return _completed(args, stdout=f"{BASE_SHA}\n")
        if args[:3] == ["git", "status", "--porcelain"]:
            return _completed(args, stdout=status_out)
        if args[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _completed(args, stdout=branch_out)
        if args[:3] == ["git", "rev-parse", "HEAD"]:
            return _completed(args, stdout=head_out)
        raise AssertionError(f"Unexpected git command: {args}")

    manager = GitWorktreeManager(runner=fake_runner)
    req = WorktreeRequest(
        repo_root=repo_root,
        worktrees_root=worktrees_root,
        task_id="SH-03-3",
        branch="codex/sh-03-3",
        base_sha=BASE_SHA,
    )
    with pytest.raises(RuntimeError, match=err_fragment):
        manager.prepare(req)


def test_git_worktree_manager_prepare_rejects_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root = tmp_path / "repo"
    worktrees_root = tmp_path / "worktrees"
    target = worktrees_root / "sh-03-3"
    repo_root.mkdir()
    target.mkdir(parents=True)

    monkeypatch.setattr(wm_mod, "is_linked", lambda p: p.resolve() == target.resolve())

    def fake_runner(
        args: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        return _completed(args, stdout=f"{BASE_SHA}\n")

    manager = GitWorktreeManager(runner=fake_runner)
    req = WorktreeRequest(
        repo_root=repo_root,
        worktrees_root=worktrees_root,
        task_id="SH-03-3",
        branch="codex/sh-03-3",
        base_sha=BASE_SHA,
    )
    with pytest.raises(ValueError, match="symlink"):
        manager.prepare(req)


def test_git_worktree_manager_cleanup_and_main_guard(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    wt_path = tmp_path / "worktrees" / "sh-03-3"
    repo_root.mkdir()
    wt_path.mkdir(parents=True)

    calls: list[list[str]] = []

    def fake_runner(
        args: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        calls.append(list(args))
        if args[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _completed(args, stdout="codex/sh-03-3\n")
        return _completed(args)

    manager = GitWorktreeManager(runner=fake_runner)
    assert manager.cleanup(repo_root, wt_path, remove_branch=True) is True
    assert ["git", "worktree", "remove", str(wt_path.resolve())] in calls
    assert ["git", "worktree", "prune"] in calls
    assert ["git", "branch", "-d", "codex/sh-03-3"] in calls

    # Non-existent path returns False.
    assert manager.cleanup(repo_root, tmp_path / "missing-wt") is False

    # Refuses to cleanup main branch.
    def main_runner(
        args: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        if args[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return _completed(args, stdout="main\n")
        raise AssertionError("Should not execute remove on main")

    main_manager = GitWorktreeManager(runner=main_runner)
    with pytest.raises(ValueError, match="main"):
        main_manager.cleanup(repo_root, wt_path, remove_branch=True)

    # Refuses to remove repo_root itself.
    with pytest.raises(ValueError, match="main repository"):
        manager.cleanup(repo_root, repo_root)


def test_collect_git_handoff_metadata(tmp_path: Path) -> None:
    wt_root = tmp_path / "wt"
    wt_root.mkdir()

    def fake_runner(
        args: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        if args == ["git", "rev-parse", "HEAD"]:
            return _completed(args, stdout=f"{HEAD_SHA}\n")
        if args == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return _completed(args, stdout="codex/sh-03-3-auto-handoff\n")
        if args[:3] == ["git", "diff", "--name-only"]:
            return _completed(
                args,
                stdout=(
                    "tests/test_worktree_handoff.py\n"
                    "../unsafe.py\n"
                    "src/agent_workflow/application/runtime/worktree_handoff.py\n"
                ),
            )
        if args[:3] == ["git", "diff", "--stat"]:
            return _completed(args, stdout=" 2 files changed, 100 insertions(+)\n")
        raise AssertionError(f"Unexpected git command: {args}")

    meta = collect_git_handoff_metadata(wt_root, BASE_SHA, runner=fake_runner)
    assert meta["head_sha"] == HEAD_SHA
    assert meta["branch"] == "codex/sh-03-3-auto-handoff"
    assert meta["changed_files"] == (
        "src/agent_workflow/application/runtime/worktree_handoff.py",
        "tests/test_worktree_handoff.py",
    )
    assert meta["diff_stat"] == "2 files changed, 100 insertions(+)"


# ---------------------------------------------------------------------------
# CLI tests (prepare, cleanup, build-pr with --json)
# ---------------------------------------------------------------------------


class _FakeManager:
    def __init__(self, lease: WorktreeLease) -> None:
        self._lease = lease
        self.cleanup_calls: list[tuple[Path, Path, bool]] = []

    def prepare(self, request: WorktreeRequest) -> WorktreeLease:
        return self._lease

    def cleanup(
        self,
        repo_root: Path,
        worktree_path: Path,
        *,
        remove_branch: bool = False,
    ) -> bool:
        self.cleanup_calls.append((repo_root, worktree_path, remove_branch))
        return True


def test_cli_prepare_cleanup_and_build_pr_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lease = WorktreeLease(
        task_id="SH-03-3",
        branch="codex/sh-03-3-auto-handoff",
        base_sha=BASE_SHA,
        worktree_path=tmp_path / "sh-03-3-auto-handoff",
        created=True,
    )
    fake_manager = _FakeManager(lease)

    rc = cli_mod.main(
        [
            "prepare",
            "--repo-root",
            str(tmp_path / "repo"),
            "--worktrees-root",
            str(tmp_path / "wts"),
            "--task-id",
            "SH-03-3",
            "--branch",
            "codex/sh-03-3-auto-handoff",
            "--base-sha",
            BASE_SHA,
            "--slug",
            "sh-03-3-auto-handoff",
            "--json",
        ],
        manager=fake_manager,
    )
    assert rc == 0
    prep_out = json.loads(capsys.readouterr().out)
    assert prep_out["task_id"] == "SH-03-3"
    assert prep_out["created"] is True

    rc = cli_mod.main(
        [
            "cleanup",
            "--repo-root",
            str(tmp_path / "repo"),
            "--worktree-path",
            str(tmp_path / "sh-03-3-auto-handoff"),
            "--remove-branch",
            "--json",
        ],
        manager=fake_manager,
    )
    assert rc == 0
    clean_out = json.loads(capsys.readouterr().out)
    assert clean_out["removed"] is True
    assert fake_manager.cleanup_calls[0][2] is True

    verify_json_file = tmp_path / "verify.json"
    verify_json_file.write_text(
        json.dumps(
            {
                "passed": True,
                "compact_output": "PASS (2 test file(s)): 10 passed",
                "tests_run": [
                    "tests/test_architecture_policy.py",
                    "tests/test_worktree_handoff.py",
                ],
            }
        ),
        encoding="utf-8",
    )

    def fake_collector(root: Path, base_sha: str) -> dict[str, object]:
        return {
            "head_sha": HEAD_SHA,
            "branch": "codex/sh-03-3-auto-handoff",
            "changed_files": (
                "src/agent_workflow/application/runtime/worktree_handoff.py",
                "tests/test_worktree_handoff.py",
            ),
            "diff_stat": "2 files changed, 50 insertions(+)",
        }

    rc = cli_mod.main(
        [
            "build-pr",
            "--root",
            str(tmp_path),
            "--task-id",
            "SH-03-3",
            "--title",
            "Auto-Worktree Prepare & Auto PR Handoff Builder",
            "--base-sha",
            BASE_SHA,
            "--ac",
            "Scoped verify_fast passes",
            "--verify-json",
            str(verify_json_file),
            "--json",
        ],
        manager=fake_manager,
        metadata_collector=fake_collector,
    )
    assert rc == 0
    pr_out = json.loads(capsys.readouterr().out)
    assert pr_out["title"] == "SH-03-3: Auto-Worktree Prepare & Auto PR Handoff Builder"
    assert PR_HANDOFF_FOOTER in pr_out["body"]
    assert len(pr_out["body"]) <= 6000
    assert "`PASS`" in pr_out["body"]
    assert "- [ ] Scoped verify_fast passes" in pr_out["body"]


def test_cli_returns_nonzero_on_invalid_input(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli_mod.main(
        [
            "prepare",
            "--repo-root",
            str(tmp_path),
            "--worktrees-root",
            str(tmp_path),
            "--task-id",
            "SH-03-3",
            "--branch=-bad",
            "--base-sha",
            BASE_SHA,
        ]
    )
    assert rc == 1
    assert "ERROR:" in capsys.readouterr().err
