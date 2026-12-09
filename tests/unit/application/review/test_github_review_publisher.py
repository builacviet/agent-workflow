"""Unit tests for SH-02B-4 Trusted Tech Lead GitHub Review Publisher (AC-01, AC-02)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from agent_workflow.app_config import TechLeadGitHubConfig
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.review.publisher import (
    MAX_REVIEW_BODY_CHARS,
    ReviewPublishRequest,
    ReviewPublishResult,
    format_review_markdown,
    idempotency_marker,
    map_verdict_to_github_event,
)
from agent_workflow.application.review.use_cases.write_contracts import ReviewFinding
from agent_workflow.application.techlead.dtos import GitHubPullRequest, GitHubReview
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.infrastructure.review.github_publisher import (
    TrustedGitHubReviewPublisher,
)

HEAD_SHA = "a" * 40
OTHER_SHA = "b" * 40
REPO = "builacviet/agent-workflow"


def _config(tmp_path: Path) -> TechLeadGitHubConfig:
    pem = tmp_path / "wf-teamlead.pem"
    pem.write_text("-----BEGIN PRIVATE KEY-----\nSECRET-KEY-DATA\n", encoding="utf-8")
    return TechLeadGitHubConfig(
        app_id=101,
        installation_id=202,
        app_slug="builacviet-wfc-teamlead",
        bot_id=303,
        key_file=pem,
    )


def _request(
    *,
    verdict: WorkflowStatus = WorkflowStatus.APPROVED,
    findings: tuple[ReviewFinding, ...] = (),
    summary: str = "All acceptance criteria satisfied.",
    review_round: int = 1,
    head_sha: str = HEAD_SHA,
) -> ReviewPublishRequest:
    return ReviewPublishRequest(
        task_id="SH-02B-4",
        repository=REPO,
        pr_number=42,
        reviewed_head_sha=head_sha,
        review_round=review_round,
        verdict=verdict,
        summary=summary,
        findings=findings,
        prior_resolutions={},
    )


def test_map_verdict_to_github_event_maps_supported_and_fails_closed():
    assert map_verdict_to_github_event(WorkflowStatus.APPROVED) == "APPROVE"
    assert (
        map_verdict_to_github_event(WorkflowStatus.CHANGES_REQUESTED)
        == "REQUEST_CHANGES"
    )
    assert map_verdict_to_github_event(WorkflowStatus.ESCALATED) == "COMMENT"

    for invalid in (
        WorkflowStatus.DRAFT,
        WorkflowStatus.AWAITING_HANDOFF,
        WorkflowStatus.READY_IN_REVIEW,
        WorkflowStatus.IN_REVIEW,
        "APPROVED",  # type: ignore[arg-type]
    ):
        with pytest.raises(InvalidApplicationRequestError):
            map_verdict_to_github_event(invalid)


def test_format_review_markdown_is_deterministic_concise_and_bounded():
    finding_with_line = ReviewFinding(
        finding_id="F-1",
        severity="high",
        acceptance_criterion="AC-02",
        file_path="src/agent_workflow/infrastructure/review/github_publisher.py",
        line=55,
        description="Missing exact HEAD check.",
        suggested_correction="Verify pr.head_sha == request.reviewed_head_sha.",
        required_verification="pytest",
    )
    finding_no_line = ReviewFinding(
        finding_id="F-2",
        severity="medium",
        acceptance_criterion="AC-01",
        file_path="src/agent_workflow/application/review/publisher.py",
        line=None,
        description="Control chars\x07present.",
        suggested_correction="Sanitize control chars.",
        required_verification="pytest",
    )
    req = _request(
        verdict=WorkflowStatus.CHANGES_REQUESTED,
        summary="Two findings must be resolved.",
        findings=(finding_with_line, finding_no_line),
    )

    body_1 = format_review_markdown(req)
    body_2 = format_review_markdown(req)
    assert body_1 == body_2
    marker = idempotency_marker("SH-02B-4", 1, HEAD_SHA)
    assert body_1.startswith(marker)
    assert "Round 1 (`CHANGES_REQUESTED`)" in body_1
    assert "Two findings must be resolved." in body_1
    assert "`src/agent_workflow/infrastructure/review/github_publisher.py:55`" in body_1
    assert "`src/agent_workflow/application/review/publisher.py`" in body_1
    assert "\x07" not in body_1

    long_req = _request(summary="X" * 5000)
    long_body = format_review_markdown(long_req)
    assert len(long_body) <= MAX_REVIEW_BODY_CHARS
    assert long_body.startswith(marker)
    assert long_body.endswith("...")


def test_trusted_publisher_publishes_native_review_on_exact_head(tmp_path: Path):
    cfg = _config(tmp_path)
    fake_client = AsyncMock()
    fake_client.get_pr.return_value = GitHubPullRequest(
        repository=REPO,
        number=42,
        head_sha=HEAD_SHA,
        state="open",
        draft=True,
        url=f"https://github.com/{REPO}/pull/42",
    )
    fake_client.list_reviews.return_value = ()
    fake_client.submit_review.return_value = GitHubReview(
        id=9001,
        commit_id=HEAD_SHA,
        author=cfg.bot_login,
        url=f"https://github.com/{REPO}/pull/42#pullrequestreview-9001",
        state="APPROVED",
    )

    publisher = TrustedGitHubReviewPublisher(
        cfg, client_factory=lambda _cfg, _repo: fake_client
    )
    result = publisher.publish(_request(verdict=WorkflowStatus.APPROVED))

    assert result == ReviewPublishResult(
        published=True,
        duplicate=False,
        review_id=9001,
        html_url=f"https://github.com/{REPO}/pull/42#pullrequestreview-9001",
        state="APPROVED",
    )
    fake_client.get_pr.assert_awaited_once_with(42)
    fake_client.list_reviews.assert_awaited_once_with(42)
    fake_client.submit_review.assert_awaited_once()
    pr_num, sha, event, body = fake_client.submit_review.call_args.args
    assert pr_num == 42
    assert sha == HEAD_SHA
    assert event == "APPROVE"
    assert idempotency_marker("SH-02B-4", 1, HEAD_SHA) in body


def test_trusted_publisher_fails_closed_on_head_mismatch_or_closed_pr(tmp_path: Path):
    cfg = _config(tmp_path)
    for pr_state, pr_sha in (("open", OTHER_SHA), ("closed", HEAD_SHA)):
        fake_client = AsyncMock()
        fake_client.get_pr.return_value = GitHubPullRequest(
            repository=REPO,
            number=42,
            head_sha=pr_sha,
            state=pr_state,
            draft=False,
            url=f"https://github.com/{REPO}/pull/42",
        )
        publisher = TrustedGitHubReviewPublisher(
            cfg, client_factory=lambda _cfg, _repo: fake_client
        )
        with pytest.raises(TechLeadError, match="HEAD|closed"):
            publisher.publish(_request())
        fake_client.list_reviews.assert_not_called()
        fake_client.submit_review.assert_not_called()


def test_trusted_publisher_deduplicates_existing_matching_review(tmp_path: Path):
    cfg = _config(tmp_path)
    marker = idempotency_marker("SH-02B-4", 1, HEAD_SHA)
    fake_client = AsyncMock()
    fake_client.get_pr.return_value = GitHubPullRequest(
        repository=REPO,
        number=42,
        head_sha=HEAD_SHA,
        state="open",
        draft=True,
        url=f"https://github.com/{REPO}/pull/42",
    )
    fake_client.list_reviews.return_value = (
        {
            "id": 777,
            "user": {"login": cfg.bot_login, "id": cfg.bot_id, "type": "Bot"},
            "commit_id": HEAD_SHA,
            "body": f"{marker}\n### Tech Lead Review",
            "state": "APPROVED",
            "html_url": f"https://github.com/{REPO}/pull/42#pullrequestreview-777",
        },
    )

    publisher = TrustedGitHubReviewPublisher(
        cfg, client_factory=lambda _cfg, _repo: fake_client
    )
    result = publisher.publish(_request())

    assert result == ReviewPublishResult(
        published=False,
        duplicate=True,
        review_id=777,
        html_url=f"https://github.com/{REPO}/pull/42#pullrequestreview-777",
        state="APPROVED",
    )
    fake_client.submit_review.assert_not_called()


def test_trusted_publisher_ignores_non_matching_existing_reviews(tmp_path: Path):
    cfg = _config(tmp_path)
    marker = idempotency_marker("SH-02B-4", 1, HEAD_SHA)
    fake_client = AsyncMock()
    fake_client.get_pr.return_value = GitHubPullRequest(
        repository=REPO,
        number=42,
        head_sha=HEAD_SHA,
        state="open",
        draft=True,
        url=f"https://github.com/{REPO}/pull/42",
    )
    fake_client.list_reviews.return_value = (
        # Different bot login
        {
            "id": 10,
            "user": {"login": "other-bot[bot]"},
            "commit_id": HEAD_SHA,
            "body": marker,
            "state": "COMMENTED",
        },
        # Different commit_id
        {
            "id": 11,
            "user": {"login": cfg.bot_login},
            "commit_id": OTHER_SHA,
            "body": marker,
            "state": "APPROVED",
        },
        # Missing marker
        {
            "id": 12,
            "user": {"login": cfg.bot_login},
            "commit_id": HEAD_SHA,
            "body": "Manual comment without marker",
            "state": "COMMENTED",
        },
    )
    fake_client.submit_review.return_value = GitHubReview(
        id=9002,
        commit_id=HEAD_SHA,
        author=cfg.bot_login,
        url=f"https://github.com/{REPO}/pull/42#pullrequestreview-9002",
        state="COMMENTED",
    )

    publisher = TrustedGitHubReviewPublisher(
        cfg, client_factory=lambda _cfg, _repo: fake_client
    )
    result = publisher.publish(_request(verdict=WorkflowStatus.ESCALATED))

    assert result.published is True
    assert result.duplicate is False
    assert result.review_id == 9002
    assert fake_client.submit_review.call_args.args[2] == "COMMENT"
