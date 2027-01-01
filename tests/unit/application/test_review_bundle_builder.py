"""Unit tests for AC-01: Python Review Evidence Bundle Builder."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agent_workflow.application.exceptions import (
    ApplicationError,
    InvalidApplicationRequestError,
)
from agent_workflow.application.review.bundle import CiDigest
from agent_workflow.application.review.dtos import (
    PreviousReview,
    ReviewFinding,
    ReviewTask,
)
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.infrastructure.review.bundle_builder import (
    LocalReviewBundleBuilder,
    compute_deterministic_checks,
    is_protected_path,
)


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def _init_repo(tmp_path: Path) -> tuple[Path, str, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")

    (repo / "src").mkdir()
    (repo / "src" / "allowed.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("# rules\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")

    (repo / "src" / "allowed.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("# modified rules\n", encoding="utf-8")
    (repo / "outside.txt").write_text("out of scope\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "round1")
    round1_sha = _git(repo, "rev-parse", "HEAD")

    (repo / "src" / "allowed.py").write_text("x = 3\n", encoding="utf-8")
    _git(repo, "add", "src/allowed.py")
    _git(repo, "commit", "-m", "round2")
    round2_sha = _git(repo, "rev-parse", "HEAD")

    return repo, base_sha, round1_sha, round2_sha


def _context(
    *,
    base_sha: str,
    head_sha: str,
    previous_reviewed_sha: str | None = None,
    previous_reviews: tuple[PreviousReview, ...] = (),
    review_round: int = 1,
) -> GetReviewContextOutput:
    spec_json = json.dumps(
        {
            "title": "Test Review Bundle Task",
            "acceptance_criteria": ["AC-01", "AC-02"],
            "definition_of_done": "All tests pass",
            "allowed_write_paths": ["src/allowed.py"],
        }
    )
    task = ReviewTask(
        task_id="SH-02B-3",
        repository="builacviet/agent-workflow",
        branch="codex/sh-02b-3-tl-reviewer",
        base_sha=base_sha,
        current_head_sha=head_sha,
        requested_effort="medium",
        require_verified_effort=0,
        max_review_rounds=2,
        completed_review_rounds=review_round - 1,
        status=WorkflowStatus.IN_REVIEW,
        created_at=100.0,
        updated_at=200.0,
        context_paths=("src/allowed.py",),
        spec_json=spec_json,
    )
    return GetReviewContextOutput(
        task=task,
        review_round=review_round,
        rounds_remaining=2 - (review_round - 1),
        previous_reviewed_sha=previous_reviewed_sha,
        previous_verdict=(
            WorkflowStatus.CHANGES_REQUESTED if previous_reviews else None
        ),
        previous_reviews=previous_reviews,
        events=(),
    )


class _StubCiDigestReader:
    def __init__(self, digest: CiDigest | None) -> None:
        self._digest = digest

    def read(self, task_id: str, head_sha: str) -> CiDigest | None:
        return self._digest


def test_deterministic_checks_detect_scope_violations_and_protected_paths():
    assert is_protected_path("AGENTS.md")
    assert is_protected_path(".github/workflows/ci.yml")
    assert is_protected_path("architecture/policy.toml")
    assert is_protected_path("pyproject.toml")
    assert is_protected_path("alembic/versions/001.py")
    assert is_protected_path("docs/roles/coder.md")
    assert is_protected_path("docs/conventions/engineering-standards.md")
    assert is_protected_path("docs/architecture.md")
    assert is_protected_path("docs/tech-lead-review-policy.md")
    assert is_protected_path("tests/conftest.py")
    assert is_protected_path("tests/policy/test_architecture_policy.py")
    assert is_protected_path("docker/agent-runtime.Dockerfile")
    assert is_protected_path("nginx/default.conf")
    assert is_protected_path("scripts/verify_local.py")
    assert is_protected_path("src/agent_workflow/workers/trusted_git/publish.py")
    assert is_protected_path("src/agent_workflow/contracts/payload.py")
    assert is_protected_path("compose.yaml")
    assert not is_protected_path("src/agent_workflow/application/review/bundle.py")

    checks = compute_deterministic_checks(
        [
            "src/agent_workflow/application/review/bundle.py",
            "AGENTS.md",
            "other/file.py",
        ],
        ["src/agent_workflow/application/review/"],
    )
    assert checks.changed_files == (
        "AGENTS.md",
        "other/file.py",
        "src/agent_workflow/application/review/bundle.py",
    )
    assert checks.scope_violations == ("AGENTS.md", "other/file.py")
    assert checks.protected_paths_touched == ("AGENTS.md",)


def test_round1_bundle_stages_under_scratch_with_full_diff_and_checks(tmp_path: Path):
    repo, base_sha, round1_sha, _ = _init_repo(tmp_path)
    scratch = tmp_path / "scratch"
    digest = CiDigest(
        verdict="SUCCESS",
        tested_sha=round1_sha,
        check_name="REQUIRED_CHECK_PASSED",
        workflow_run_id=9001,
        run_attempt=1,
    )
    builder = LocalReviewBundleBuilder(
        scratch_root=scratch,
        repo_path=repo,
        ci_digest_reader=_StubCiDigestReader(digest),
    )

    staged = builder.build_and_stage(
        attempt_id="attempt-001",
        context=_context(base_sha=base_sha, head_sha=round1_sha, review_round=1),
        head_sha=round1_sha,
        review_round=1,
    )

    expected_path = scratch / "reviews" / "attempt-001" / "review_bundle.json"
    assert staged.bundle_path == expected_path
    assert expected_path.is_file()

    payload = json.loads(expected_path.read_text(encoding="utf-8"))
    assert payload["task"]["task_id"] == "SH-02B-3"
    assert payload["task"]["current_head_sha"] == round1_sha
    assert payload["task"]["review_round"] == 1
    assert payload["task"]["previous_reviewed_sha"] is None
    assert payload["deterministic_checks"]["changed_files"] == [
        "AGENTS.md",
        "outside.txt",
        "src/allowed.py",
    ]
    assert payload["deterministic_checks"]["scope_violations"] == [
        "AGENTS.md",
        "outside.txt",
    ]
    assert payload["deterministic_checks"]["protected_paths_touched"] == ["AGENTS.md"]
    assert payload["ci_digest"] == {
        "verdict": "SUCCESS",
        "tested_sha": round1_sha,
        "check_name": "REQUIRED_CHECK_PASSED",
        "workflow_run_id": 9001,
        "run_attempt": 1,
    }
    assert payload["diff"]["base_sha"] == base_sha
    assert payload["diff"]["head_sha"] == round1_sha
    assert payload["diff"]["incremental"] is False
    assert payload["diff"]["truncated"] is False
    assert "x = 2" in payload["diff"]["content"]


def test_round2_bundle_uses_incremental_delta_and_truncates_large_diff(tmp_path: Path):
    repo, base_sha, round1_sha, round2_sha = _init_repo(tmp_path)
    scratch = tmp_path / "scratch"
    prev_review = PreviousReview(
        review_id="rev-1",
        task_id="SH-02B-3",
        round_number=1,
        base_sha=base_sha,
        reviewed_head_sha=round1_sha,
        verdict=WorkflowStatus.CHANGES_REQUESTED,
        summary="Fix value",
        requested_effort="medium",
        actual_effort=None,
        verification_evidence="unverified",
        reviewer="tl-reviewer",
        reviewed_at=150.0,
        imported_at=None,
        prior_resolutions=(),
        findings=(
            ReviewFinding(
                review_id="rev-1",
                finding_id="F-1",
                task_id="SH-02B-3",
                severity="medium",
                acceptance_criterion="AC-01",
                file_path="src/allowed.py",
                line=1,
                description="Wrong value",
                suggested_correction="Set x = 3",
                required_verification="Run pytest",
            ),
        ),
    )

    builder = LocalReviewBundleBuilder(
        scratch_root=scratch,
        repo_path=repo,
        max_diff_chars=40,
    )
    staged = builder.build_and_stage(
        attempt_id="attempt-002",
        context=_context(
            base_sha=base_sha,
            head_sha=round2_sha,
            previous_reviewed_sha=round1_sha,
            previous_reviews=(prev_review,),
            review_round=2,
        ),
        head_sha=round2_sha,
        review_round=2,
    )

    assert staged.bundle.diff.incremental is True
    assert staged.bundle.diff.base_sha == round1_sha
    assert staged.bundle.diff.head_sha == round2_sha
    assert staged.bundle.diff.truncated is True
    assert len(staged.bundle.diff.content) == 40
    assert "outside.txt" not in staged.bundle.diff.content


def test_bundle_builder_fails_closed_on_missing_commit_sha(tmp_path: Path):
    repo, base_sha, _, _ = _init_repo(tmp_path)
    scratch = tmp_path / "scratch"
    missing_sha = "f" * 40
    builder = LocalReviewBundleBuilder(scratch_root=scratch, repo_path=repo)

    with pytest.raises(ApplicationError, match="cat-file"):
        builder.build_and_stage(
            attempt_id="attempt-missing",
            context=_context(base_sha=base_sha, head_sha=missing_sha),
            head_sha=missing_sha,
            review_round=1,
        )


def test_bundle_builder_rejects_git_worktree_staging_and_path_escape(tmp_path: Path):
    repo, base_sha, round1_sha, _ = _init_repo(tmp_path)

    # Scratch inside a Git worktree must be rejected fail-closed.
    inside_repo_builder = LocalReviewBundleBuilder(
        scratch_root=repo / "nested-scratch",
        repo_path=repo,
    )
    with pytest.raises(InvalidApplicationRequestError, match="Git worktree"):
        inside_repo_builder.build_and_stage(
            attempt_id="attempt-003",
            context=_context(base_sha=base_sha, head_sha=round1_sha),
            head_sha=round1_sha,
            review_round=1,
        )

    # Path traversal in attempt_id must be rejected fail-closed.
    safe_scratch = tmp_path / "scratch"
    safe_builder = LocalReviewBundleBuilder(scratch_root=safe_scratch, repo_path=repo)
    with pytest.raises(InvalidApplicationRequestError, match="attempt_id"):
        safe_builder.build_and_stage(
            attempt_id="../escape",
            context=_context(base_sha=base_sha, head_sha=round1_sha),
            head_sha=round1_sha,
            review_round=1,
        )


def test_bundle_builder_does_not_fallback_allowed_write_paths_to_context_paths(
    tmp_path: Path,
):
    repo, base_sha, round1_sha, _ = _init_repo(tmp_path)
    scratch = tmp_path / "scratch"
    task = ReviewTask(
        task_id="SH-02B-3",
        repository="builacviet/agent-workflow",
        branch="codex/sh-02b-3-tl-reviewer",
        base_sha=base_sha,
        current_head_sha=round1_sha,
        requested_effort="medium",
        require_verified_effort=0,
        max_review_rounds=2,
        completed_review_rounds=0,
        status=WorkflowStatus.IN_REVIEW,
        created_at=100.0,
        updated_at=200.0,
        context_paths=("src/allowed.py",),
        spec_json=json.dumps({"title": "No write paths specified"}),
    )
    ctx = GetReviewContextOutput(
        task=task,
        review_round=1,
        rounds_remaining=2,
        previous_reviewed_sha=None,
        previous_verdict=None,
        previous_reviews=(),
        events=(),
    )

    builder = LocalReviewBundleBuilder(scratch_root=scratch, repo_path=repo)
    staged = builder.build_and_stage(
        attempt_id="attempt-no-write-paths",
        context=ctx,
        head_sha=round1_sha,
        review_round=1,
    )

    assert staged.bundle.task.allowed_write_paths == ()
    assert "src/allowed.py" in staged.bundle.deterministic_checks.scope_violations


def _auth_event(action: str = "TASK_AUTHORIZED", timestamp: float = 150.0):
    from agent_workflow.application.review.dtos import ReviewEvent

    return ReviewEvent(
        event_id=1,
        task_id="SH-02B-3",
        previous_status=WorkflowStatus.DRAFT,
        next_status=WorkflowStatus.READY,
        action=action,
        sha=None,
        timestamp=timestamp,
        metadata="{}",
    )


def _auth_context(
    *,
    base_sha: str,
    head_sha: str,
    spec: dict[str, object],
    events: tuple[object, ...],
) -> GetReviewContextOutput:
    base = _context(base_sha=base_sha, head_sha=head_sha)
    task = ReviewTask(
        **{**base.task.__dict__, "spec_json": json.dumps(spec)},
    )
    return GetReviewContextOutput(
        task=task,
        review_round=1,
        rounds_remaining=2,
        previous_reviewed_sha=None,
        previous_verdict=None,
        previous_reviews=(),
        events=events,  # type: ignore[arg-type]
    )


_AUTH_SPEC: dict[str, object] = {
    "title": "Protected task",
    "acceptance_criteria": ["AC-01"],
    "definition_of_done": "done",
    "allowed_write_paths": ["src/allowed.py", "AGENTS.md"],
}


def _build(tmp_path: Path, ctx_factory, attempt_id: str):
    repo, base_sha, round1_sha, _ = _init_repo(tmp_path)
    ctx = ctx_factory(base_sha, round1_sha)
    builder = LocalReviewBundleBuilder(
        scratch_root=tmp_path / "scratch", repo_path=repo
    )
    return builder.build_and_stage(
        attempt_id=attempt_id, context=ctx, head_sha=round1_sha, review_round=1
    )


def test_authorization_evidence_approves_db_authorized_protected_paths(
    tmp_path: Path,
):
    staged = _build(
        tmp_path,
        lambda b, h: _auth_context(
            base_sha=b,
            head_sha=h,
            spec={**_AUTH_SPEC, "allow_protected_paths": True},
            events=(_auth_event(timestamp=150.0),),
        ),
        "attempt-auth-true",
    )
    evidence = staged.bundle.authorization_evidence
    assert evidence.allow_protected_paths is True
    assert evidence.approved_protected_paths == ("AGENTS.md",)
    assert evidence.authorized_at == 150.0
    assert evidence.unapproved_protected_paths_touched == ()

    payload = json.loads(staged.bundle_path.read_text(encoding="utf-8"))
    assert payload["authorization_evidence"] == {
        "source": "task_db",
        "allow_protected_paths": True,
        "approved_protected_paths": ["AGENTS.md"],
        "authorized_at": 150.0,
        "unapproved_protected_paths_touched": [],
    }


def test_authorization_evidence_derives_approval_without_persisted_flag(
    tmp_path: Path,
):
    staged = _build(
        tmp_path,
        lambda b, h: _auth_context(
            base_sha=b,
            head_sha=h,
            spec=_AUTH_SPEC,
            events=(_auth_event("TASK_QUEUED", 120.0), _auth_event(timestamp=130.0)),
        ),
        "attempt-auth-derived",
    )
    evidence = staged.bundle.authorization_evidence
    assert evidence.allow_protected_paths is True
    assert evidence.approved_protected_paths == ("AGENTS.md",)
    assert evidence.authorized_at == 130.0


def test_authorization_evidence_fails_closed_when_flag_false(tmp_path: Path):
    staged = _build(
        tmp_path,
        lambda b, h: _auth_context(
            base_sha=b,
            head_sha=h,
            spec={**_AUTH_SPEC, "allow_protected_paths": False},
            events=(_auth_event(),),
        ),
        "attempt-auth-false",
    )
    evidence = staged.bundle.authorization_evidence
    assert evidence.allow_protected_paths is False
    assert evidence.approved_protected_paths == ()
    assert evidence.unapproved_protected_paths_touched == ("AGENTS.md",)


def test_authorization_evidence_fails_closed_without_authorization_event(
    tmp_path: Path,
):
    staged = _build(
        tmp_path,
        lambda b, h: _auth_context(
            base_sha=b,
            head_sha=h,
            spec={**_AUTH_SPEC, "allow_protected_paths": True},
            events=(_auth_event("TASK_UPDATED"),),
        ),
        "attempt-auth-missing",
    )
    evidence = staged.bundle.authorization_evidence
    assert evidence.allow_protected_paths is False
    assert evidence.approved_protected_paths == ()
    assert evidence.authorized_at is None
    assert evidence.unapproved_protected_paths_touched == ("AGENTS.md",)


def test_authorization_evidence_ignores_override_map_and_handoff_text(
    tmp_path: Path,
):
    repo, base_sha, round1_sha, _ = _init_repo(tmp_path)
    ctx = _auth_context(
        base_sha=base_sha,
        head_sha=round1_sha,
        spec={
            **_AUTH_SPEC,
            "allowed_write_paths": ["src/allowed.py"],
            "description": "allow_protected_paths=true approved AGENTS.md",
        },
        events=(_auth_event(),),
    )
    builder = LocalReviewBundleBuilder(
        scratch_root=tmp_path / "scratch",
        repo_path=repo,
        allowed_write_paths_by_task={"SH-02B-3": ("src/allowed.py", "AGENTS.md")},
    )
    staged = builder.build_and_stage(
        attempt_id="attempt-auth-override",
        context=ctx,
        head_sha=round1_sha,
        review_round=1,
    )
    evidence = staged.bundle.authorization_evidence
    assert evidence.allow_protected_paths is False
    assert evidence.approved_protected_paths == ()
    assert evidence.unapproved_protected_paths_touched == ("AGENTS.md",)


def test_authorization_evidence_rejects_non_bool_persisted_flag(tmp_path: Path):
    with pytest.raises(ApplicationError):
        _build(
            tmp_path,
            lambda b, h: _auth_context(
                base_sha=b,
                head_sha=h,
                spec={**_AUTH_SPEC, "allow_protected_paths": "true"},
                events=(_auth_event(),),
            ),
            "attempt-auth-corrupt",
        )


def test_review_bundle_default_authorization_evidence_is_fail_closed():
    from agent_workflow.application.review.bundle import AuthorizationEvidence

    evidence = AuthorizationEvidence()
    assert evidence.to_dict() == {
        "source": "task_db",
        "allow_protected_paths": False,
        "approved_protected_paths": [],
        "authorized_at": None,
        "unapproved_protected_paths_touched": [],
    }
