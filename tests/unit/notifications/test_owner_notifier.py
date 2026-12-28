"""Unit tests for SH-02B-5 Owner notifications (AC-01, AC-02, AC-03)."""

from __future__ import annotations

import ast
import logging
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

import httpx
import pytest

from agent_workflow.app_config import (
    AppConfig,
    GitHubSettings,
    ResolvedControllerSettings,
    SystemSettings,
    WorkerSettings,
)
from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.dispatch.run_dispatch_pass import RunDispatchPassUseCase
from agent_workflow.application.notifications import (
    MAX_NOTIFICATION_TEXT_LENGTH,
    NotificationResult,
    OwnerNotification,
    format_owner_notification_text,
)
from agent_workflow.application.review.bundle import (
    DeterministicChecks,
    ReviewBundle,
    ReviewBundleDiff,
    ReviewBundleTask,
    ReviewVerdictPayload,
    StagedReviewBundle,
)
from agent_workflow.application.review.dtos import (
    PreviousReview,
    ReviewFinding,
    ReviewQueueItem,
    ReviewTask,
)
from agent_workflow.application.review.publisher import ReviewPublishResult
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.review.use_cases.run_review_pass import (
    RunReviewPassUseCase,
)
from agent_workflow.application.review.use_cases.write_contracts import (
    ClaimReviewOutput,
    SubmitReviewOutput,
)
from agent_workflow.application.runtime.dtos import RuntimeSpec
from agent_workflow.composition import dispatch_deps, review_deps
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.infrastructure.notifications.telegram import (
    NoOpOwnerNotifier,
    TelegramOwnerNotifier,
    load_optional_owner_notifier,
)

VALID_TOKEN = "123456789:ABCDEF_ghijklmNOPQR-1234567890"
VALID_CHAT_ID = "-1001234567890"
BASE_SHA = "1" * 40
HEAD_SHA = "2" * 40


# ---------------------------------------------------------------------------
# AC-01: Application Notification Port, DTO & Formatter
# ---------------------------------------------------------------------------


def test_owner_notification_is_immutable_and_validates_fields() -> None:
    notification = OwnerNotification(
        event_type="APPROVED",
        task_id="SH-02B-5",
        repository="builacviet/agent-workflow",
        head_sha=HEAD_SHA,
        pr_url="https://github.com/builacviet/agent-workflow/pull/99",
        review_round=1,
        summary="All checks passed.",
    )
    with pytest.raises(FrozenInstanceError):
        notification.task_id = "OTHER"  # type: ignore[misc]

    with pytest.raises(ValueError, match="event_type"):
        OwnerNotification(
            event_type="INVALID",  # type: ignore[arg-type]
            task_id="T-1",
            repository="owner/repo",
        )
    with pytest.raises(ValueError, match="task_id"):
        OwnerNotification(event_type="APPROVED", task_id="   ", repository="owner/repo")
    with pytest.raises(ValueError, match="repository"):
        OwnerNotification(event_type="APPROVED", task_id="T-1", repository="  ")
    with pytest.raises(ValueError, match="review_round"):
        OwnerNotification(
            event_type="APPROVED",
            task_id="T-1",
            repository="owner/repo",
            review_round=0,
        )


def test_format_owner_notification_text_distinguishes_events_and_strips_controls() -> (
    None
):
    approved = format_owner_notification_text(
        OwnerNotification(
            event_type="APPROVED",
            task_id="SH-02B-5",
            repository="builacviet/agent-workflow",
            head_sha=HEAD_SHA,
            review_round=1,
            pr_url="https://github.com/builacviet/agent-workflow/pull/10",
            summary="Clean\x00\x07\napproved\tmerge",
        )
    )
    assert "[APPROVED] Ready for Owner merge" in approved
    assert "Task: SH-02B-5" in approved
    assert f"HEAD: {HEAD_SHA}" in approved
    assert "PR: https://github.com/builacviet/agent-workflow/pull/10" in approved
    assert "Summary: Clean approved merge" in approved
    assert "\x00" not in approved
    assert "\x07" not in approved

    escalated = format_owner_notification_text(
        OwnerNotification(
            event_type="ESCALATED",
            task_id="SH-02B-5",
            repository="builacviet/agent-workflow",
            review_round=2,
            summary="Still failing AC-02",
        )
    )
    assert "[ESCALATED] Exceeded 2 review rounds" in escalated
    assert "Round: 2" in escalated

    blocked = format_owner_notification_text(
        OwnerNotification(
            event_type="BLOCKED",
            task_id="SH-02B-5",
            repository="builacviet/agent-workflow",
            dispatch_id="disp-42",
            head_sha=HEAD_SHA,
            reason="RuntimeError:\x1b[31m boom\r\nline2",
        )
    )
    assert "[BLOCKED] Coder/dispatch blocked" in blocked
    assert "Dispatch: disp-42" in blocked
    assert "\x1b" not in blocked
    assert "Reason: RuntimeError:[31m boom line2" in blocked


def test_format_owner_notification_text_is_bounded_to_3500_chars() -> None:
    huge = format_owner_notification_text(
        OwnerNotification(
            event_type="BLOCKED",
            task_id="SH-02B-5",
            repository="builacviet/agent-workflow",
            reason="x" * 5000,
        )
    )
    assert len(huge) <= MAX_NOTIFICATION_TEXT_LENGTH
    assert huge.endswith("...")


def test_application_notifications_has_zero_httpx_imports() -> None:
    notifications_dir = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "agent_workflow"
        / "application"
        / "notifications"
    )
    for py_file in notifications_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("httpx")
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("httpx")


# ---------------------------------------------------------------------------
# AC-02: Host Telegram Adapter & Factory
# ---------------------------------------------------------------------------


def test_noop_owner_notifier_skips() -> None:
    notifier = NoOpOwnerNotifier()
    result = notifier.notify(
        OwnerNotification(
            event_type="APPROVED",
            task_id="SH-02B-5",
            repository="builacviet/agent-workflow",
        )
    )
    assert result == NotificationResult(sent=False, skipped=True, error=None)


def test_load_optional_owner_notifier_factory_env_validation() -> None:
    assert isinstance(load_optional_owner_notifier({}), NoOpOwnerNotifier)
    assert isinstance(
        load_optional_owner_notifier(
            {"TELEGRAM_BOT_TOKEN": "  ", "TELEGRAM_CHAT_ID": ""}
        ),
        NoOpOwnerNotifier,
    )

    with pytest.raises(ValueError, match="must be set together"):
        load_optional_owner_notifier({"TELEGRAM_BOT_TOKEN": VALID_TOKEN})

    with pytest.raises(ValueError, match="must be set together"):
        load_optional_owner_notifier({"TELEGRAM_CHAT_ID": VALID_CHAT_ID})

    bad_token = "secret-invalid-token/with-slash"
    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN") as exc_info:
        load_optional_owner_notifier(
            {"TELEGRAM_BOT_TOKEN": bad_token, "TELEGRAM_CHAT_ID": VALID_CHAT_ID}
        )
    assert bad_token not in str(exc_info.value)

    with pytest.raises(ValueError, match="TELEGRAM_CHAT_ID"):
        load_optional_owner_notifier(
            {"TELEGRAM_BOT_TOKEN": VALID_TOKEN, "TELEGRAM_CHAT_ID": "not a chat id"}
        )

    notifier = load_optional_owner_notifier(
        {"TELEGRAM_BOT_TOKEN": VALID_TOKEN, "TELEGRAM_CHAT_ID": "@owner_alerts"}
    )
    assert isinstance(notifier, TelegramOwnerNotifier)
    assert VALID_TOKEN not in repr(notifier)


def test_telegram_notifier_sends_expected_request() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    notifier = TelegramOwnerNotifier(
        bot_token=VALID_TOKEN,
        chat_id=VALID_CHAT_ID,
        transport=httpx.MockTransport(handler),
    )
    result = notifier.notify(
        OwnerNotification(
            event_type="APPROVED",
            task_id="SH-02B-5",
            repository="builacviet/agent-workflow",
            head_sha=HEAD_SHA,
        )
    )
    assert result == NotificationResult(sent=True)
    assert len(captured) == 1
    assert captured[0].method == "POST"
    assert (
        str(captured[0].url) == f"https://api.telegram.org/bot{VALID_TOKEN}/sendMessage"
    )
    assert b'"chat_id":"-1001234567890"' in captured[0].content
    assert b'"disable_web_page_preview":true' in captured[0].content


def test_telegram_notifier_retries_once_on_5xx_then_succeeds() -> None:
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(200, json={"ok": True})

    notifier = TelegramOwnerNotifier(
        bot_token=VALID_TOKEN,
        chat_id=VALID_CHAT_ID,
        transport=httpx.MockTransport(handler),
    )
    result = notifier.notify(
        OwnerNotification(
            event_type="ESCALATED",
            task_id="SH-02B-5",
            repository="builacviet/agent-workflow",
        )
    )
    assert result == NotificationResult(sent=True)
    assert attempts == 2


def test_telegram_notifier_retries_once_on_transport_error_and_never_leaks_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout(f"timeout reaching {request.url}", request=request)

    notifier = TelegramOwnerNotifier(
        bot_token=VALID_TOKEN,
        chat_id=VALID_CHAT_ID,
        transport=httpx.MockTransport(handler),
    )
    with caplog.at_level(logging.WARNING):
        result = notifier.notify(
            OwnerNotification(
                event_type="BLOCKED",
                task_id="SH-02B-5",
                repository="builacviet/agent-workflow",
                reason="Worker failed",
            )
        )

    assert attempts == 2
    assert result.sent is False
    assert result.skipped is False
    assert result.error == "telegram transport error (ReadTimeout)"
    assert VALID_TOKEN not in (result.error or "")
    assert any("SH-02B-5" in rec.message for rec in caplog.records)
    for rec in caplog.records:
        assert VALID_TOKEN not in rec.getMessage()


def test_telegram_notifier_does_not_retry_4xx_and_handles_ok_false(
    caplog: pytest.LogCaptureFixture,
) -> None:
    attempts = 0

    def handler_401(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})

    notifier = TelegramOwnerNotifier(
        bot_token=VALID_TOKEN,
        chat_id=VALID_CHAT_ID,
        transport=httpx.MockTransport(handler_401),
    )
    with caplog.at_level(logging.WARNING):
        result = notifier.notify(
            OwnerNotification(
                event_type="APPROVED",
                task_id="SH-02B-5",
                repository="builacviet/agent-workflow",
            )
        )

    assert attempts == 1
    assert result == NotificationResult(sent=False, error="telegram HTTP 401")
    for rec in caplog.records:
        assert VALID_TOKEN not in rec.getMessage()

    notifier_ok_false = TelegramOwnerNotifier(
        bot_token=VALID_TOKEN,
        chat_id=VALID_CHAT_ID,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"ok": False})
        ),
    )
    result_ok_false = notifier_ok_false.notify(
        OwnerNotification(
            event_type="APPROVED",
            task_id="SH-02B-5",
            repository="builacviet/agent-workflow",
        )
    )
    assert result_ok_false == NotificationResult(
        sent=False, error="telegram api returned ok=false"
    )


# ---------------------------------------------------------------------------
# AC-03: Wiring into RunReviewPassUseCase, RunDispatchPassUseCase & Composition
# ---------------------------------------------------------------------------


def _make_review_use_case(
    tmp_path: Path,
    *,
    verdict: str,
    review_round: int = 1,
    previous_reviews: tuple[PreviousReview, ...] = (),
    findings: list[dict[str, object]] | None = None,
    prior_resolutions: dict[str, str] | None = None,
    owner_notifier: Mock | None = None,
    github_publisher: Mock | None = None,
    pr_number_reader: Mock | None = None,
) -> tuple[RunReviewPassUseCase, list[str]]:
    order: list[str] = []
    task = ReviewTask(
        task_id="SH-02B-5",
        repository="builacviet/agent-workflow",
        branch="codex/sh-02b-5-telegram-notifier",
        base_sha=BASE_SHA,
        current_head_sha=HEAD_SHA,
        requested_effort="medium",
        require_verified_effort=0,
        max_review_rounds=2,
        completed_review_rounds=review_round - 1,
        status=WorkflowStatus.READY_IN_REVIEW,
        created_at=100.0,
        updated_at=200.0,
        context_paths=("src/a.py",),
        spec_json='{"title": "Notifier"}',
    )
    context = GetReviewContextOutput(
        task=task,
        review_round=review_round,
        rounds_remaining=2 - (review_round - 1),
        previous_reviewed_sha=(
            previous_reviews[-1].reviewed_head_sha if previous_reviews else None
        ),
        previous_verdict=(previous_reviews[-1].verdict if previous_reviews else None),
        previous_reviews=previous_reviews,
        events=(),
    )

    list_queue = Mock()
    list_queue.execute.return_value = (
        ReviewQueueItem(
            task_id="SH-02B-5",
            title="Notifier",
            repository="builacviet/agent-workflow",
            branch="codex/sh-02b-5-telegram-notifier",
            head_sha=HEAD_SHA,
            requested_effort="medium",
            review_round=review_round,
        ),
    )
    get_context = Mock()
    get_context.execute.return_value = context
    claim_review = Mock()
    claim_review.execute.return_value = ClaimReviewOutput(
        claim_token="claim-1",
        task_id="SH-02B-5",
        reviewed_sha=HEAD_SHA,
        review_round=review_round,
        lease_expiration=9999.0,
    )

    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_text("{}", encoding="utf-8")
    bundle_builder = Mock()
    bundle_builder.build_and_stage.return_value = StagedReviewBundle(
        attempt_id="claim-1",
        bundle_path=bundle_path,
        bundle=ReviewBundle(
            task=ReviewBundleTask(
                task_id="SH-02B-5",
                title="Notifier",
                repository="builacviet/agent-workflow",
                branch="codex/sh-02b-5-telegram-notifier",
                base_sha=BASE_SHA,
                current_head_sha=HEAD_SHA,
                acceptance_criteria=("AC-01",),
                definition_of_done="Tests pass",
                allowed_write_paths=("src/a.py",),
                review_round=review_round,
                rounds_remaining=2 - (review_round - 1),
                previous_reviewed_sha=None,
                previous_reviews=(),
            ),
            deterministic_checks=DeterministicChecks((), (), ()),
            ci_digest=None,
            diff=ReviewBundleDiff(BASE_SHA, HEAD_SHA, False, "diff", False),
        ),
    )

    executor = Mock()
    executor.execute.return_value = ReviewVerdictPayload(
        verdict=verdict,
        summary=f"Verdict is {verdict}",
        findings=findings or [],
        prior_resolutions=prior_resolutions or {},
    )

    submit_review = Mock()

    def _submit(_inp):
        order.append("submit")
        return SubmitReviewOutput(
            task_id="SH-02B-5",
            verdict=verdict,
            reviewed_head_sha=HEAD_SHA,
            review_id="rev-1",
            review_round=review_round,
        )

    submit_review.execute.side_effect = _submit

    if github_publisher is not None:
        orig_pub = github_publisher.publish.side_effect

        def _pub(req):
            order.append("github_publish")
            return (
                orig_pub(req)
                if orig_pub is not None
                else github_publisher.publish.return_value
            )

        github_publisher.publish.side_effect = _pub

    if owner_notifier is not None:
        orig_notify = owner_notifier.notify.side_effect

        def _notify(note):
            order.append("notify")
            if orig_notify is not None:
                return orig_notify(note)
            return NotificationResult(sent=True)

        owner_notifier.notify.side_effect = _notify

    uc = RunReviewPassUseCase(
        list_queue=list_queue,
        get_context=get_context,
        claim_review=claim_review,
        submit_review=submit_review,
        bundle_builder=bundle_builder,
        executor=executor,
        resolve_runtime_spec=lambda _ctx: RuntimeSpec(
            "claude", "anthropic", "m", "high"
        ),
        github_publisher=github_publisher,
        pr_number_reader=pr_number_reader,
        owner_notifier=owner_notifier,
    )
    return uc, order


def test_run_review_pass_notifies_approved_after_submit_and_publish(
    tmp_path: Path,
) -> None:
    notifier = Mock()
    publisher = Mock()
    publisher.publish.return_value = ReviewPublishResult(
        published=True,
        duplicate=False,
        review_id=55,
        html_url="https://github.com/builacviet/agent-workflow/pull/55#pullrequestreview-55",
        state="APPROVED",
    )
    pr_reader = Mock()
    pr_reader.read_pr_number.return_value = 55

    uc, order = _make_review_use_case(
        tmp_path,
        verdict="APPROVED",
        owner_notifier=notifier,
        github_publisher=publisher,
        pr_number_reader=pr_reader,
    )

    out = uc.execute()
    assert out.reviewed is True
    assert order == ["submit", "github_publish", "notify"]
    notifier.notify.assert_called_once()
    note = notifier.notify.call_args.args[0]
    assert note == OwnerNotification(
        event_type="APPROVED",
        task_id="SH-02B-5",
        repository="builacviet/agent-workflow",
        head_sha=HEAD_SHA,
        pr_url="https://github.com/builacviet/agent-workflow/pull/55#pullrequestreview-55",
        review_round=1,
        summary="Verdict is APPROVED",
    )


def test_run_review_pass_notifies_escalated_and_swallows_notifier_errors(
    tmp_path: Path,
) -> None:
    prior = PreviousReview(
        review_id="rev-r1",
        task_id="SH-02B-5",
        round_number=1,
        base_sha=BASE_SHA,
        reviewed_head_sha="3" * 40,
        verdict=WorkflowStatus.CHANGES_REQUESTED,
        summary="Round 1 findings",
        requested_effort="medium",
        actual_effort=None,
        verification_evidence="unverified",
        reviewer="tl-reviewer",
        reviewed_at=110.0,
        imported_at=None,
        prior_resolutions=(),
        findings=(
            ReviewFinding(
                review_id="rev-r1",
                finding_id="F-1",
                task_id="SH-02B-5",
                severity="high",
                acceptance_criterion="AC-01",
                file_path="src/a.py",
                line=1,
                description="Missing check",
                suggested_correction="Add check",
                required_verification="pytest",
            ),
        ),
    )
    notifier = Mock()
    notifier.notify.side_effect = RuntimeError("unexpected notifier crash")

    uc, order = _make_review_use_case(
        tmp_path,
        verdict="ESCALATED",
        review_round=2,
        previous_reviews=(prior,),
        prior_resolutions={"F-1": "NOT_FIXED"},
        owner_notifier=notifier,
    )

    out = uc.execute()
    assert out.reviewed is True
    assert out.verdict == "ESCALATED"
    assert order == ["submit", "notify"]
    assert notifier.notify.call_args.args[0].event_type == "ESCALATED"


def test_run_review_pass_does_not_notify_on_changes_requested(tmp_path: Path) -> None:
    notifier = Mock()
    uc, order = _make_review_use_case(
        tmp_path,
        verdict="CHANGES_REQUESTED",
        findings=[
            {
                "finding_id": "F-1",
                "severity": "high",
                "acceptance_criterion": "AC-01",
                "file_path": "src/a.py",
                "description": "Missing check",
                "suggested_correction": "Add check",
                "required_verification": "pytest",
            }
        ],
        owner_notifier=notifier,
    )
    out = uc.execute()
    assert out.verdict == "CHANGES_REQUESTED"
    assert order == ["submit"]
    notifier.notify.assert_not_called()


def _make_dispatch_ports() -> Mock:
    effects = Mock()
    effects.leadership.try_acquire.return_value = True
    effects.leadership.is_held.return_value = True
    effects.dispatch.claim.return_value = DispatchClaim(
        dispatch_id="disp-1",
        task_id="SH-02B-5",
        input_sha=HEAD_SHA,
        deadline=9_999_999_999.0,
        round_number=1,
        identity=DispatchIdentity(1, 2, "fixture-app", 123),
    )
    effects.assignment.get_coder_assignment.return_value = {
        "task_id": "SH-02B-5",
        "status": "CHANGES_REQUESTED",
        "completed_review_rounds": 1,
        "base_sha": BASE_SHA,
        "current_head_sha": HEAD_SHA,
        "details": SimpleNamespace(
            context=SimpleNamespace(
                task=SimpleNamespace(repository="builacviet/agent-workflow")
            )
        ),
    }
    effects.agent_execution.execute.return_value = SimpleNamespace(head_sha=HEAD_SHA)
    return effects


def test_run_dispatch_pass_notifies_blocked_after_block_commits() -> None:
    effects = _make_dispatch_ports()
    order: list[str] = []
    effects.dispatch.block.side_effect = lambda _did: order.append("block")
    effects.agent_execution.execute.side_effect = RuntimeError("worker\ncrashed\x00")

    notifier = Mock()
    notifier.notify.side_effect = lambda _note: (
        order.append("notify"),
        NotificationResult(sent=True),
    )[1]

    uc = RunDispatchPassUseCase(
        effects.leadership,
        effects.dispatch,
        effects.assignment,
        effects.agent_execution,
        owner_notifier=notifier,
    )
    with pytest.raises(RuntimeError, match="worker"):
        uc.execute({"SH-02B-5"})

    assert order == ["block", "notify"]
    note = notifier.notify.call_args.args[0]
    assert note == OwnerNotification(
        event_type="BLOCKED",
        task_id="SH-02B-5",
        repository="builacviet/agent-workflow",
        head_sha=HEAD_SHA,
        dispatch_id="disp-1",
        reason="RuntimeError: worker crashed",
    )


def test_run_dispatch_pass_does_not_notify_on_keyboard_interrupt() -> None:
    effects = _make_dispatch_ports()
    effects.agent_execution.execute.side_effect = KeyboardInterrupt()
    notifier = Mock()

    uc = RunDispatchPassUseCase(
        effects.leadership,
        effects.dispatch,
        effects.assignment,
        effects.agent_execution,
        owner_notifier=notifier,
    )
    with pytest.raises(KeyboardInterrupt):
        uc.execute({"SH-02B-5"})

    effects.dispatch.block.assert_called_once_with("disp-1", ANY, error_code=ANY)
    notifier.notify.assert_not_called()


def test_run_dispatch_pass_swallows_notifier_exception_and_reraises_original() -> None:
    effects = _make_dispatch_ports()
    effects.agent_execution.execute.side_effect = ValueError("original failure")
    notifier = Mock()
    notifier.notify.side_effect = RuntimeError("notifier exploded")

    uc = RunDispatchPassUseCase(
        effects.leadership,
        effects.dispatch,
        effects.assignment,
        effects.agent_execution,
        owner_notifier=notifier,
    )
    with pytest.raises(ValueError, match="original failure"):
        uc.execute({"SH-02B-5"})

    effects.dispatch.block.assert_called_once_with("disp-1", ANY, error_code=ANY)
    notifier.notify.assert_called_once()


def test_composition_review_deps_fails_closed_on_partial_telegram_env(
    tmp_path: Path,
) -> None:
    app_config = AppConfig(
        pg_runtime_dsn="postgresql+psycopg://user:pass@127.0.0.1/workflow_ci",
        system=SystemSettings(
            repository="builacviet/agent-workflow",
            scratch="/tmp/review-scratch",
        ),
    )
    settings = ResolvedControllerSettings(
        app_config=app_config,
        controller=GitHubSettings(
            app_id=1, installation_id=2, app_slug="app", bot_id=3, pem="/tmp/unused.pem"
        ),
        worker=None,
    )
    with (
        patch.object(review_deps.PostgresFactory, "open") as open_pg,
        pytest.raises(ValueError, match="must be set together"),
    ):
        with review_deps.compose_review_execution(
            settings, repo_path=tmp_path, environ={"TELEGRAM_BOT_TOKEN": VALID_TOKEN}
        ):
            pass
    open_pg.assert_not_called()


def test_composition_dispatch_deps_fails_closed_on_partial_telegram_env(
    tmp_path: Path,
) -> None:
    app_config = AppConfig(
        pg_runtime_dsn="postgresql+psycopg://user:pass@127.0.0.1/workflow_ci",
    )
    worker = WorkerSettings(
        app_id=1,
        installation_id=2,
        app_slug="coder-bot",
        bot_id=3,
        pem="/tmp/unused.pem",
        agent_runtime_image_id="sha256:" + "a" * 64,
    )
    settings = ResolvedControllerSettings(
        app_config=app_config,
        controller=GitHubSettings(
            app_id=1, installation_id=2, app_slug="app", bot_id=3, pem="/tmp/unused.pem"
        ),
        worker=worker,
    )
    with (
        patch.object(dispatch_deps, "validate_sandbox_state_dir"),
        patch.object(dispatch_deps, "validate_dispatch_worker_config"),
        patch.object(dispatch_deps.PostgresFactory, "open") as open_pg,
        pytest.raises(ValueError, match="must be set together"),
    ):
        with dispatch_deps.compose_dispatch_execution(
            settings, environ={"TELEGRAM_CHAT_ID": VALID_CHAT_ID}
        ):
            pass
    open_pg.assert_not_called()


def test_composition_dispatch_deps_omits_owner_notifier_kwarg_when_noop() -> None:
    app_config = AppConfig(
        pg_runtime_dsn="postgresql+psycopg://user:pass@127.0.0.1/workflow_ci",
    )
    worker = WorkerSettings(
        app_id=1,
        installation_id=2,
        app_slug="coder-bot",
        bot_id=3,
        pem="/tmp/unused.pem",
        agent_runtime_image_id="sha256:" + "a" * 64,
    )
    settings = ResolvedControllerSettings(
        app_config=app_config,
        controller=GitHubSettings(
            app_id=1, installation_id=2, app_slug="app", bot_id=3, pem="/tmp/unused.pem"
        ),
        worker=worker,
    )
    fake_factory = Mock()
    fake_factory.__enter__ = Mock(return_value=fake_factory)
    fake_factory.__exit__ = Mock(return_value=False)

    seen_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def legacy_create(config, factory, *, registry, app_config):
        seen_calls.append(
            ((config, factory), {"registry": registry, "app_config": app_config})
        )
        return Mock()

    with (
        patch.object(dispatch_deps, "validate_sandbox_state_dir"),
        patch.object(dispatch_deps, "validate_dispatch_worker_config"),
        patch.object(dispatch_deps.PostgresFactory, "open", return_value=fake_factory),
        patch.object(
            dispatch_deps, "create_dispatch_use_case", side_effect=legacy_create
        ),
    ):
        with dispatch_deps.compose_dispatch_execution(settings, environ={}):
            pass

    assert len(seen_calls) == 1

    with (
        patch.object(dispatch_deps, "validate_sandbox_state_dir"),
        patch.object(dispatch_deps, "validate_dispatch_worker_config"),
        patch.object(dispatch_deps.PostgresFactory, "open", return_value=fake_factory),
        patch.object(dispatch_deps, "create_dispatch_use_case") as create_mock,
    ):
        with dispatch_deps.compose_dispatch_execution(
            settings,
            environ={
                "TELEGRAM_BOT_TOKEN": VALID_TOKEN,
                "TELEGRAM_CHAT_ID": VALID_CHAT_ID,
            },
        ):
            pass

    create_mock.assert_called_once()
    assert isinstance(
        create_mock.call_args.kwargs["owner_notifier"], TelegramOwnerNotifier
    )
