"""Unit tests for SH-04E-2 Zero-LLM PR Conversation Comment on Corrective Publish."""

from __future__ import annotations

import json
import logging
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from agent_workflow.app_config import WorkerSettings
from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeContractError,
)
from agent_workflow.application.review.dtos import (
    ReviewEvent,
    ReviewFinding,
    ReviewTask,
)
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.corrective_comment import (
    MAX_CORRECTIVE_COMMENT_CHARS,
    CorrectiveCommentRequest,
    CorrectiveCommentResult,
    ICorrectivePrCommenter,
    corrective_comment_marker,
    format_corrective_comment_markdown,
)
from agent_workflow.application.runtime.dtos import (
    RuntimePlan,
    RuntimeSpec,
    WorkerResult,
)
from agent_workflow.application.runtime.ports import (
    ICiTracking,
    IDispatchEvidence,
    IRuntimeEngine,
    IRuntimeRegistry,
    IRuntimeWorkspace,
    PublishedResult,
    RuntimeAdapters,
)
from agent_workflow.application.runtime.services.agent_execution import (
    AgentExecutionService,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
)
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.infrastructure.git.github_corrective_commenter import (
    TrustedGitHubCorrectiveCommenter,
)

HEAD_SHA = "c" * 40
PREV_SHA = "b" * 40
BASE_SHA = "a" * 40


def _worker_config(tmp_path: Path) -> WorkerSettings:
    pem = tmp_path / "coder-app.pem"
    pem.write_text("-----BEGIN PRIVATE KEY-----\nSECRET-KEY\n", encoding="utf-8")
    return WorkerSettings(
        repository=REPOSITORY,
        app_id=101,
        installation_id=202,
        app_slug="builacviet-wfc-coder",
        bot_id=303,
        pem=str(pem),
    )


def _comment_request(**overrides) -> CorrectiveCommentRequest:
    defaults = dict(
        task_id="SH-04E-2",
        repository=REPOSITORY,
        pr_number=42,
        review_round=2,
        head_sha=HEAD_SHA,
        previous_reviewed_sha=PREV_SHA,
        branch="codex/sh-04e-2",
        unresolved_findings_count=3,
        test_summary="python -m pytest -q -- tests/unit/test_x.py: exit 0",
    )
    defaults.update(overrides)
    return CorrectiveCommentRequest(**defaults)


def test_format_corrective_comment_markdown_zero_llm_template_and_bounds():
    req = _comment_request()
    body = format_corrective_comment_markdown(req)
    marker = corrective_comment_marker("SH-04E-2", 2, HEAD_SHA)

    assert body.startswith(marker)
    assert "### Corrective Fix Pushed — Round 2" in body
    assert "`SH-04E-2`" in body
    assert f"https://github.com/{REPOSITORY}/commit/{HEAD_SHA}" in body
    assert f"`{HEAD_SHA[:7]}`" in body
    assert f"`{PREV_SHA}`" in body
    assert "3 unresolved finding(s)" in body
    assert req.test_summary in body

    long_req = _comment_request(test_summary="x" * 3000)
    bounded = format_corrective_comment_markdown(long_req)
    assert len(bounded) == MAX_CORRECTIVE_COMMENT_CHARS
    assert bounded.endswith("...")


def test_format_corrective_comment_markdown_distinguishes_ci_auto_repair_attempt():
    req = _comment_request(
        review_round=1,
        previous_reviewed_sha=None,
        unresolved_findings_count=0,
        comment_kind="ci_repair",
        ci_repair_attempt=1,
        max_ci_repair_attempts=2,
    )
    body = format_corrective_comment_markdown(req)

    assert "### CI Auto-Repair Fix Pushed — Attempt 1/2" in body
    assert "Corrective Fix Pushed — Round" not in body
    assert "Previous Reviewed SHA" not in body
    assert "Findings Addressed" not in body


@pytest.mark.parametrize(
    "overrides",
    [
        {"task_id": "   "},
        {"repository": "invalid-repo"},
        {"pr_number": 0},
        {"review_round": 0},
        {"head_sha": ""},
        {"comment_kind": "unknown"},
        {"comment_kind": "ci_repair", "ci_repair_attempt": None},
        {"comment_kind": "ci_repair", "ci_repair_attempt": 0},
        {
            "comment_kind": "ci_repair",
            "ci_repair_attempt": 1,
            "max_ci_repair_attempts": 0,
        },
    ],
)
def test_format_corrective_comment_markdown_fails_closed(overrides):
    with pytest.raises(InvalidApplicationRequestError):
        format_corrective_comment_markdown(_comment_request(**overrides))


def test_trusted_github_corrective_commenter_posts_and_deduplicates(tmp_path: Path):
    config = _worker_config(tmp_path)
    marker = corrective_comment_marker("SH-04E-2", 2, HEAD_SHA)
    expires_at = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    calls: list[tuple[str, str]] = []
    existing_comments: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path.endswith("/access_tokens"):
            return httpx.Response(
                201,
                json={
                    "token": "ghs_test_token_123",
                    "expires_at": expires_at,
                    "permissions": {"metadata": "read", "pull_requests": "write"},
                    "repositories": [{"full_name": REPOSITORY}],
                },
            )
        if (
            request.method == "GET"
            and request.url.path == f"/repos/{REPOSITORY}/pulls/42"
        ):
            return httpx.Response(200, json={"number": 42, "state": "open"})
        if (
            request.method == "GET"
            and request.url.path == f"/repos/{REPOSITORY}/issues/42/comments"
        ):
            return httpx.Response(200, json=existing_comments)
        if (
            request.method == "POST"
            and request.url.path == f"/repos/{REPOSITORY}/issues/42/comments"
        ):
            payload = json.loads(request.content)
            assert marker in payload["body"]
            return httpx.Response(
                201,
                json={
                    "id": 9001,
                    "html_url": f"https://github.com/{REPOSITORY}/pull/42#issuecomment-9001",
                    "user": {"login": "builacviet-wfc-coder[bot]"},
                    "body": payload["body"],
                },
            )
        return httpx.Response(404, json={"message": "not found"})

    commenter = TrustedGitHubCorrectiveCommenter(
        config,
        transport=httpx.MockTransport(handler),
        signer=lambda payload, key, algorithm: "jwt.assertion.token",
    )

    first = commenter.post_comment(_comment_request())
    assert first == CorrectiveCommentResult(
        published=True,
        duplicate=False,
        comment_id=9001,
        html_url=f"https://github.com/{REPOSITORY}/pull/42#issuecomment-9001",
    )
    assert ("POST", f"/repos/{REPOSITORY}/issues/42/comments") in calls

    # Retry with the same marker already present on the PR -> idempotent skip
    calls.clear()
    existing_comments.append(
        {
            "id": 9001,
            "html_url": f"https://github.com/{REPOSITORY}/pull/42#issuecomment-9001",
            "user": {"login": "builacviet-wfc-coder[bot]"},
            "body": f"{marker}\n### Corrective Fix Pushed — Round 2",
        }
    )
    second = commenter.post_comment(_comment_request())
    assert second == CorrectiveCommentResult(
        published=False,
        duplicate=True,
        comment_id=9001,
        html_url=f"https://github.com/{REPOSITORY}/pull/42#issuecomment-9001",
    )
    assert ("POST", f"/repos/{REPOSITORY}/issues/42/comments") not in calls


def test_trusted_github_corrective_commenter_rejects_closed_pr(tmp_path: Path):
    config = _worker_config(tmp_path)
    expires_at = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/access_tokens"):
            return httpx.Response(
                201,
                json={
                    "token": "ghs_test_token_123",
                    "expires_at": expires_at,
                    "permissions": {"metadata": "read", "pull_requests": "write"},
                    "repositories": [{"full_name": REPOSITORY}],
                },
            )
        if (
            request.method == "GET"
            and request.url.path == f"/repos/{REPOSITORY}/pulls/42"
        ):
            return httpx.Response(200, json={"number": 42, "state": "closed"})
        return httpx.Response(404, json={"message": "not found"})

    commenter = TrustedGitHubCorrectiveCommenter(
        config,
        transport=httpx.MockTransport(handler),
        signer=lambda payload, key, algorithm: "jwt.assertion.token",
    )
    with pytest.raises(TechLeadError, match="closed"):
        commenter.post_comment(_comment_request())


def test_trusted_github_corrective_commenter_fails_closed_when_pagination_limit_reached(
    tmp_path: Path,
):
    config = _worker_config(tmp_path)
    expires_at = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    calls: list[tuple[str, str]] = []
    pages_requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path.endswith("/access_tokens"):
            return httpx.Response(
                201,
                json={
                    "token": "ghs_test_token_123",
                    "expires_at": expires_at,
                    "permissions": {"metadata": "read", "pull_requests": "write"},
                    "repositories": [{"full_name": REPOSITORY}],
                },
            )
        if (
            request.method == "GET"
            and request.url.path == f"/repos/{REPOSITORY}/pulls/42"
        ):
            return httpx.Response(200, json={"number": 42, "state": "open"})
        if (
            request.method == "GET"
            and request.url.path == f"/repos/{REPOSITORY}/issues/42/comments"
        ):
            page = request.url.params.get("page", "")
            pages_requested.append(page)
            return httpx.Response(
                200,
                json=[
                    {
                        "id": int(page) * 1000 + idx,
                        "user": {"login": "other-user"},
                        "body": f"unrelated comment {page}-{idx}",
                    }
                    for idx in range(100)
                ],
            )
        return httpx.Response(404, json={"message": "unexpected request"})

    commenter = TrustedGitHubCorrectiveCommenter(
        config,
        transport=httpx.MockTransport(handler),
        signer=lambda payload, key, algorithm: "jwt.assertion.token",
    )

    with pytest.raises(TechLeadError, match="page limit"):
        commenter.post_comment(_comment_request())

    assert pages_requested == [str(p) for p in range(1, 11)]
    assert ("POST", f"/repos/{REPOSITORY}/issues/42/comments") not in calls


def test_trusted_github_corrective_commenter_deduplicates_on_subsequent_page(
    tmp_path: Path,
):
    config = _worker_config(tmp_path)
    marker = corrective_comment_marker("SH-04E-2", 2, HEAD_SHA)
    expires_at = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    calls: list[tuple[str, str]] = []
    pages_requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path.endswith("/access_tokens"):
            return httpx.Response(
                201,
                json={
                    "token": "ghs_test_token_123",
                    "expires_at": expires_at,
                    "permissions": {"metadata": "read", "pull_requests": "write"},
                    "repositories": [{"full_name": REPOSITORY}],
                },
            )
        if (
            request.method == "GET"
            and request.url.path == f"/repos/{REPOSITORY}/pulls/42"
        ):
            return httpx.Response(200, json={"number": 42, "state": "open"})
        if (
            request.method == "GET"
            and request.url.path == f"/repos/{REPOSITORY}/issues/42/comments"
        ):
            page = request.url.params.get("page", "")
            pages_requested.append(page)
            if page == "1":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": 1000 + idx,
                            "user": {"login": "other-user"},
                            "body": f"unrelated comment {idx}",
                        }
                        for idx in range(100)
                    ],
                )
            if page == "2":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": 9002,
                            "html_url": f"https://github.com/{REPOSITORY}/pull/42#issuecomment-9002",
                            "user": {"login": "builacviet-wfc-coder[bot]"},
                            "body": f"{marker}\n### Corrective Fix Pushed — Round 2",
                        }
                    ],
                )
        return httpx.Response(404, json={"message": "unexpected request"})

    commenter = TrustedGitHubCorrectiveCommenter(
        config,
        transport=httpx.MockTransport(handler),
        signer=lambda payload, key, algorithm: "jwt.assertion.token",
    )

    result = commenter.post_comment(_comment_request())
    assert result == CorrectiveCommentResult(
        published=False,
        duplicate=True,
        comment_id=9002,
        html_url=f"https://github.com/{REPOSITORY}/pull/42#issuecomment-9002",
    )
    assert pages_requested == ["1", "2"]
    assert ("POST", f"/repos/{REPOSITORY}/issues/42/comments") not in calls


def _execution_fixture(
    *,
    status: WorkflowStatus,
    corrective_commenter: ICorrectivePrCommenter | None,
    publish_fails: bool = False,
    pr_url: str = f"https://github.com/{REPOSITORY}/pull/42",
    completed_review_rounds: int | None = None,
    events: tuple[ReviewEvent, ...] = (),
    unresolved_findings: tuple[tuple[ReviewFinding, str], ...] | None = None,
):
    rounds = (
        (1 if status == WorkflowStatus.CHANGES_REQUESTED else 0)
        if completed_review_rounds is None
        else completed_review_rounds
    )
    claim = DispatchClaim(
        "a" * 32,
        "SH-04E-2",
        PREV_SHA,
        9_999_999_999.0,
        rounds,
        identity=DispatchIdentity(1, 2, "builacviet-wfc-coder", 123),
    )
    task = ReviewTask(
        task_id="SH-04E-2",
        repository=REPOSITORY,
        branch="codex/sh-04e-2",
        base_sha=BASE_SHA,
        current_head_sha=PREV_SHA
        if status == WorkflowStatus.CHANGES_REQUESTED
        else None,
        requested_effort="medium",
        require_verified_effort=0,
        max_review_rounds=2,
        completed_review_rounds=rounds,
        status=status,
        created_at=0,
        updated_at=0,
        context_paths=(),
        spec_json="{}",
    )
    finding = ReviewFinding(
        review_id="rev-1",
        finding_id="F-1",
        task_id="SH-04E-2",
        severity="medium",
        acceptance_criterion="AC-01",
        file_path="src/foo.py",
        line=10,
        description="Fix something",
        suggested_correction="Do it",
        required_verification="pytest",
    )
    findings = (
        (
            ((finding, "NOT_VERIFIED"),)
            if status == WorkflowStatus.CHANGES_REQUESTED
            else ()
        )
        if unresolved_findings is None
        else unresolved_findings
    )
    is_review_correction = status == WorkflowStatus.CHANGES_REQUESTED and rounds > 0
    details = CoderAssignmentOutput(
        GetReviewContextOutput(
            task=task,
            review_round=min(rounds + 1, 2),
            rounds_remaining=2 - rounds,
            previous_reviewed_sha=PREV_SHA if is_review_correction else None,
            previous_verdict=WorkflowStatus.CHANGES_REQUESTED
            if is_review_correction
            else None,
            previous_reviews=(),
            events=events,
        ),
        findings,
    )
    assignment = {
        "task_id": task.task_id,
        "status": task.status,
        "completed_review_rounds": task.completed_review_rounds,
        "base_sha": task.base_sha,
        "current_head_sha": task.current_head_sha,
        "details": details,
    }

    engine = Mock(spec=IRuntimeEngine)
    engine.bind_engine.return_value = nullcontext()
    engine.run_code.return_value = (b"{}", None)
    if publish_fails:

        def run_stage(c, s, mode, prompt=""):
            if mode == "publish":
                raise RuntimeContractError("push failed")
            return b""

        engine.run_stage.side_effect = run_stage

    workspace = Mock(spec=IRuntimeWorkspace)
    workspace.prepare_stage.return_value = (
        Path("/tmp/stage"),
        {
            "context": {"task_id": task.task_id},
            "input_sha": PREV_SHA,
            "deadline": 9_999_999_999.0,
            "write_paths": ["tests"],
            "handoff_path": ".handoff/SH-04E-2.md",
            "app_id": 1,
            "installation_id": 2,
            "app_slug": "builacviet-wfc-coder",
            "bot_id": 123,
        },
    )
    workspace.source.return_value = "source"
    workspace.source_digest.side_effect = ["before-digest", "after-digest"]
    workspace.validated_result.return_value = PublishedResult(HEAD_SHA, pr_url)

    registry = Mock(spec=IRuntimeRegistry)
    registry.plan.return_value = RuntimePlan(("codex",))
    registry.approved_image_id.return_value = "sha256:" + "d" * 64
    registry.result.return_value = WorkerResult(
        request=Mock(),
        declared_runtime_version="1.0",
        observed_image_id="sha256:" + "d" * 64,
        telemetry="{}",
    )

    handoff = Mock()
    handoff_provider = Mock(return_value=nullcontext(handoff))
    ci = Mock(spec=ICiTracking)

    service = AgentExecutionService(
        adapter_factory=lambda guard: RuntimeAdapters(engine, workspace),
        runtime_spec=lambda: RuntimeSpec("codex", "openai", "gpt-5"),
        registry=registry,
        assignment_payload=lambda d: {
            "task_id": d.context.task.task_id,
            "repository": d.context.task.repository,
            "branch": d.context.task.branch,
            "base_sha": d.context.task.base_sha,
            "allowed_write_paths": ["tests"],
        },
        dispatch=Mock(spec=IDispatchEvidence),
        handoff_provider=handoff_provider,
        require_ci_tracking=True,
        ci=ci,
        corrective_commenter=corrective_commenter,
    )
    return service, claim, assignment, handoff, ci


def test_agent_execution_posts_corrective_comment_only_on_changes_requested():
    commenter = Mock(spec=ICorrectivePrCommenter)
    commenter.post_comment.return_value = CorrectiveCommentResult(
        published=True, duplicate=False, comment_id=101
    )

    # Initial dispatch (READY) must NOT post corrective comment
    service, claim, assignment, _, _ = _execution_fixture(
        status=WorkflowStatus.READY, corrective_commenter=commenter
    )
    result = service.execute(claim, assignment, lambda: None)
    assert result.head_sha == HEAD_SHA
    commenter.post_comment.assert_not_called()

    # Corrective dispatch (CHANGES_REQUESTED) MUST post corrective comment after push
    service, claim, assignment, handoff, ci = _execution_fixture(
        status=WorkflowStatus.CHANGES_REQUESTED, corrective_commenter=commenter
    )
    result = service.execute(claim, assignment, lambda: None)
    assert result.head_sha == HEAD_SHA
    handoff.execute.assert_called_once()
    ci.execute.assert_called_once()
    commenter.post_comment.assert_called_once()
    posted = commenter.post_comment.call_args.args[0]
    assert posted.task_id == "SH-04E-2"
    assert posted.pr_number == 42
    assert posted.review_round == 2
    assert posted.head_sha == HEAD_SHA
    assert posted.previous_reviewed_sha == PREV_SHA
    assert posted.unresolved_findings_count == 1


def test_agent_execution_corrective_comment_is_fail_safe_on_error(caplog):
    commenter = Mock(spec=ICorrectivePrCommenter)
    commenter.post_comment.side_effect = TechLeadError("GitHub API unavailable")

    service, claim, assignment, handoff, ci = _execution_fixture(
        status=WorkflowStatus.CHANGES_REQUESTED, corrective_commenter=commenter
    )
    with caplog.at_level(logging.WARNING):
        result = service.execute(claim, assignment, lambda: None)

    assert result.head_sha == HEAD_SHA
    handoff.execute.assert_called_once()
    ci.execute.assert_called_once()
    commenter.post_comment.assert_called_once()
    assert "Corrective PR conversation comment failed" in caplog.text


def test_agent_execution_skips_corrective_comment_when_publish_fails():
    commenter = Mock(spec=ICorrectivePrCommenter)
    service, claim, assignment, _, _ = _execution_fixture(
        status=WorkflowStatus.CHANGES_REQUESTED,
        corrective_commenter=commenter,
        publish_fails=True,
    )
    with pytest.raises(RuntimeContractError, match="push failed"):
        service.execute(claim, assignment, lambda: None)
    commenter.post_comment.assert_not_called()


@pytest.mark.parametrize("repair_round", [1, 2])
def test_agent_execution_posts_ci_auto_repair_comment_label_when_triggered_by_ci(
    repair_round: int,
):
    commenter = Mock(spec=ICorrectivePrCommenter)
    commenter.post_comment.return_value = CorrectiveCommentResult(
        published=True, duplicate=False, comment_id=202
    )
    ci_event = ReviewEvent(
        event_id=10,
        task_id="SH-04E-2",
        previous_status=WorkflowStatus.READY_IN_REVIEW,
        next_status=WorkflowStatus.CHANGES_REQUESTED,
        action="CI_FAILURE_REPAIR_REQUESTED",
        sha=PREV_SHA,
        timestamp=123.0,
        metadata=json.dumps({"repair_round": repair_round}),
    )
    service, claim, assignment, _, _ = _execution_fixture(
        status=WorkflowStatus.CHANGES_REQUESTED,
        corrective_commenter=commenter,
        completed_review_rounds=0,
        events=(ci_event,),
        unresolved_findings=(),
    )

    result = service.execute(claim, assignment, lambda: None)
    assert result.head_sha == HEAD_SHA
    commenter.post_comment.assert_called_once()
    posted = commenter.post_comment.call_args.args[0]
    assert posted.comment_kind == "ci_repair"
    assert posted.ci_repair_attempt == repair_round
    assert posted.max_ci_repair_attempts == 2
    markdown = format_corrective_comment_markdown(posted)
    assert f"### CI Auto-Repair Fix Pushed — Attempt {repair_round}/2" in markdown
    assert "Corrective Fix Pushed — Round" not in markdown


def test_agent_execution_in_progress_posts_corrective_comment_only_with_head_sha():
    commenter = Mock(spec=ICorrectivePrCommenter)
    commenter.post_comment.return_value = CorrectiveCommentResult(
        published=True, duplicate=False, comment_id=303
    )

    # Initial IN_PROGRESS dispatch (current_head_sha is None) must NOT post
    service, claim, assignment, _, _ = _execution_fixture(
        status=WorkflowStatus.IN_PROGRESS, corrective_commenter=commenter
    )
    service.execute(claim, assignment, lambda: None)
    commenter.post_comment.assert_not_called()

    # Corrective IN_PROGRESS dispatch (current_head_sha is set) MUST post
    service3, claim3, assignment3, _, _ = _execution_fixture(
        status=WorkflowStatus.CHANGES_REQUESTED, corrective_commenter=commenter
    )
    assignment3_task = ReviewTask(
        task_id="SH-04E-2",
        repository=REPOSITORY,
        branch="codex/sh-04e-2",
        base_sha=BASE_SHA,
        current_head_sha=PREV_SHA,
        requested_effort="medium",
        require_verified_effort=0,
        max_review_rounds=2,
        completed_review_rounds=1,
        status=WorkflowStatus.IN_PROGRESS,
        created_at=0,
        updated_at=0,
        context_paths=(),
        spec_json="{}",
    )
    assignment3["status"] = WorkflowStatus.IN_PROGRESS
    assignment3["details"] = CoderAssignmentOutput(
        GetReviewContextOutput(
            task=assignment3_task,
            review_round=2,
            rounds_remaining=1,
            previous_reviewed_sha=PREV_SHA,
            previous_verdict=WorkflowStatus.CHANGES_REQUESTED,
            previous_reviews=(),
            events=(),
        ),
        (),
    )
    service3.execute(claim3, assignment3, lambda: None)
    commenter.post_comment.assert_called_once()
    assert commenter.post_comment.call_args.args[0].head_sha == HEAD_SHA
