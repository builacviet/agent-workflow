"""Unit tests for AC-03 (RunReviewPassUseCase) and AC-04 (Controller CLI --review-once)."""

from __future__ import annotations

import json
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent_workflow.app_config import (
    AppConfig,
    GitHubSettings,
    ResolvedControllerSettings,
)
from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    PersistenceUnavailableError,
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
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
    RunReviewPassInput,
    RunReviewPassOutput,
    RunReviewPassUseCase,
    validate_verdict_payload,
)
from agent_workflow.application.review.use_cases.write_contracts import (
    ClaimReviewOutput,
    SubmitReviewOutput,
)
from agent_workflow.application.runtime.dtos import RuntimeSpec
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.interfaces.cli import controller_cli
from agent_workflow.interfaces.cli.controller_cli import run_controller_cli

BASE_SHA = "1" * 40
HEAD_SHA = "2" * 40


def _review_context(
    *,
    review_round: int = 1,
    previous_reviews: tuple[PreviousReview, ...] = (),
) -> GetReviewContextOutput:
    task = ReviewTask(
        task_id="SH-02B-3",
        repository="builacviet/agent-workflow",
        branch="codex/sh-02b-3-tl-reviewer",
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
        spec_json=json.dumps({"title": "Review Task"}),
    )
    return GetReviewContextOutput(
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


def _staged_bundle(tmp_path: Path, attempt_id: str) -> StagedReviewBundle:
    bundle_path = tmp_path / "reviews" / attempt_id / "review_bundle.json"
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    bundle_path.write_text("{}", encoding="utf-8")
    bundle = ReviewBundle(
        task=ReviewBundleTask(
            task_id="SH-02B-3",
            title="Review Task",
            repository="builacviet/agent-workflow",
            branch="codex/sh-02b-3-tl-reviewer",
            base_sha=BASE_SHA,
            current_head_sha=HEAD_SHA,
            acceptance_criteria=("AC-01",),
            definition_of_done="Tests pass",
            allowed_write_paths=("src/a.py",),
            review_round=1,
            rounds_remaining=2,
            previous_reviewed_sha=None,
            previous_reviews=(),
        ),
        deterministic_checks=DeterministicChecks(
            changed_files=("src/a.py",),
            scope_violations=(),
            protected_paths_touched=(),
        ),
        ci_digest=None,
        diff=ReviewBundleDiff(
            base_sha=BASE_SHA,
            head_sha=HEAD_SHA,
            incremental=False,
            content="diff",
            truncated=False,
        ),
    )
    return StagedReviewBundle(
        attempt_id=attempt_id,
        bundle_path=bundle_path,
        bundle=bundle,
    )


def _prior_review() -> PreviousReview:
    return PreviousReview(
        review_id="rev-r1",
        task_id="SH-02B-3",
        round_number=1,
        base_sha=BASE_SHA,
        reviewed_head_sha="3" * 40,
        verdict=WorkflowStatus.CHANGES_REQUESTED,
        summary="Missing check",
        requested_effort="medium",
        actual_effort=None,
        verification_evidence="unverified",
        reviewer="tl-reviewer",
        reviewed_at=120.0,
        imported_at=None,
        prior_resolutions=(),
        findings=(
            ReviewFinding(
                review_id="rev-r1",
                finding_id="F-1",
                task_id="SH-02B-3",
                severity="high",
                acceptance_criterion="AC-01",
                file_path="src/a.py",
                line=10,
                description="Missing validation",
                suggested_correction="Add validation",
                required_verification="pytest",
            ),
        ),
    )


def test_run_review_pass_empty_queue_returns_not_reviewed(tmp_path: Path):
    list_queue = Mock()
    list_queue.execute.return_value = ()
    get_context = Mock()
    claim_review = Mock()
    submit_review = Mock()
    bundle_builder = Mock()
    executor = Mock()

    use_case = RunReviewPassUseCase(
        list_queue=list_queue,
        get_context=get_context,
        claim_review=claim_review,
        submit_review=submit_review,
        bundle_builder=bundle_builder,
        executor=executor,
        resolve_runtime_spec=lambda ctx: RuntimeSpec(
            "claude", "anthropic", "m", "high"
        ),
    )

    result = use_case.execute()
    assert result == RunReviewPassOutput(reviewed=False)
    get_context.execute.assert_not_called()
    claim_review.execute.assert_not_called()
    executor.execute.assert_not_called()
    submit_review.execute.assert_not_called()


def test_run_review_pass_happy_path_approved(tmp_path: Path):
    queue_item = ReviewQueueItem(
        task_id="SH-02B-3",
        title="Review Task",
        repository="builacviet/agent-workflow",
        branch="codex/sh-02b-3-tl-reviewer",
        head_sha=HEAD_SHA,
        requested_effort="medium",
        review_round=1,
    )
    list_queue = Mock()
    list_queue.execute.return_value = (queue_item,)

    get_context = Mock()
    get_context.execute.return_value = _review_context(review_round=1)

    claim_review = Mock()
    claim_review.execute.return_value = ClaimReviewOutput(
        claim_token="claim-tok-1",
        task_id="SH-02B-3",
        reviewed_sha=HEAD_SHA,
        review_round=1,
        lease_expiration=9999.0,
    )

    staged = _staged_bundle(tmp_path, "claim-tok-1")
    bundle_builder = Mock()
    bundle_builder.build_and_stage.return_value = staged

    executor = Mock()
    executor.execute.return_value = ReviewVerdictPayload(
        verdict="APPROVED",
        summary="Clean implementation matching all ACs.",
        findings=[],
        prior_resolutions={},
    )

    submit_review = Mock()
    submit_review.execute.return_value = SubmitReviewOutput(
        task_id="SH-02B-3",
        verdict="APPROVED",
        reviewed_head_sha=HEAD_SHA,
        review_id="rev-100",
        review_round=1,
    )

    spec = RuntimeSpec("claude", "anthropic", "claude-sonnet-4-6", "high")
    use_case = RunReviewPassUseCase(
        list_queue=list_queue,
        get_context=get_context,
        claim_review=claim_review,
        submit_review=submit_review,
        bundle_builder=bundle_builder,
        executor=executor,
        resolve_runtime_spec=lambda ctx: spec,
    )

    output = use_case.execute()
    assert output.reviewed is True
    assert output.task_id == "SH-02B-3"
    assert output.verdict == "APPROVED"
    assert output.review_id == "rev-100"
    assert output.bundle_path == staged.bundle_path

    exec_req = executor.execute.call_args.args[0]
    assert exec_req.runtime_spec == spec
    assert exec_req.bundle_path == staged.bundle_path
    submit_review.execute.assert_called_once()


def test_validate_verdict_payload_fails_closed_on_invalid_verdicts():
    # APPROVED with a blocking finding must fail closed
    with pytest.raises(BusinessRuleError, match="approval cannot include blocking"):
        validate_verdict_payload(
            ReviewVerdictPayload(
                verdict="APPROVED",
                summary="Looks good",
                findings=[
                    {
                        "finding_id": "F-1",
                        "severity": "high",
                        "acceptance_criterion": "AC-01",
                        "file_path": "src/a.py",
                        "description": "Minor issue",
                        "suggested_correction": "Fix it",
                        "required_verification": "pytest",
                    }
                ],
                prior_resolutions={},
            ),
            review_round=1,
            prior_finding_ids=set(),
        )


@pytest.mark.parametrize("severity", ["low", "minor", "suggestion"])
def test_approved_verdict_preserves_non_blocking_findings(severity):
    finding = {
        "finding_id": "F-1",
        "severity": severity,
        "acceptance_criterion": "AC-01",
        "file_path": "src/a.py",
        "description": "Small suggestion",
        "suggested_correction": "Consider adjustment",
        "required_verification": "pytest",
    }
    verdict, _, findings, _ = validate_verdict_payload(
        ReviewVerdictPayload(
            verdict="APPROVED",
            summary="Approved",
            findings=[finding],
            prior_resolutions={},
            blocking_count=0,
        ),
        review_round=1,
        prior_finding_ids=set(),
    )
    assert verdict is WorkflowStatus.APPROVED
    assert len(findings) == 1
    assert findings[0].severity == severity


@pytest.mark.parametrize(
    ("severity", "blocking_count"), [("high", 0), ("critical", 0), ("low", 1)]
)
def test_approved_verdict_rejects_blocking_findings(severity, blocking_count):
    with pytest.raises(BusinessRuleError, match="approval cannot include blocking"):
        validate_verdict_payload(
            ReviewVerdictPayload(
                verdict="APPROVED",
                summary="Approved",
                findings=[
                    {
                        "finding_id": "F-1",
                        "severity": severity,
                        "acceptance_criterion": "AC-01",
                        "file_path": "src/a.py",
                        "description": "Issue",
                        "suggested_correction": "Fix",
                        "required_verification": "pytest",
                    }
                ],
                prior_resolutions={},
                blocking_count=blocking_count,
            ),
            review_round=1,
            prior_finding_ids=set(),
        )

    # APPROVED with unresolved prior finding must fail closed
    with pytest.raises(BusinessRuleError, match="all prior findings fixed"):
        validate_verdict_payload(
            ReviewVerdictPayload(
                verdict="APPROVED",
                summary="Looks good",
                findings=[],
                prior_resolutions={"F-1": "NOT_FIXED"},
            ),
            review_round=2,
            prior_finding_ids={"F-1"},
        )

    # Round 2 CHANGES_REQUESTED violates 2-round cap (must be ESCALATED)
    with pytest.raises(BusinessRuleError, match="two-round policy"):
        validate_verdict_payload(
            ReviewVerdictPayload(
                verdict="CHANGES_REQUESTED",
                summary="Still broken",
                findings=[],
                prior_resolutions={"F-1": "NOT_FIXED"},
            ),
            review_round=2,
            prior_finding_ids={"F-1"},
        )

    # Round 2 ESCALATED with unresolved prior finding is valid
    verdict, _, _, resolutions = validate_verdict_payload(
        ReviewVerdictPayload(
            verdict="ESCALATED",
            summary="Unresolved after 2 rounds",
            findings=[],
            prior_resolutions={"F-1": "NOT_FIXED"},
        ),
        review_round=2,
        prior_finding_ids={"F-1"},
    )
    assert verdict is WorkflowStatus.ESCALATED
    assert resolutions == {"F-1": "NOT_FIXED"}

    # Blank summary must fail closed
    with pytest.raises(InvalidApplicationRequestError, match="summary"):
        validate_verdict_payload(
            ReviewVerdictPayload(
                verdict="APPROVED",
                summary="   ",
                findings=[],
                prior_resolutions={},
            ),
            review_round=1,
            prior_finding_ids=set(),
        )


def test_run_review_pass_does_not_submit_when_verdict_is_malformed(tmp_path: Path):
    get_context = Mock()
    get_context.execute.return_value = _review_context(
        review_round=2, previous_reviews=(_prior_review(),)
    )
    claim_review = Mock()
    claim_review.execute.return_value = ClaimReviewOutput(
        claim_token="claim-tok-2",
        task_id="SH-02B-3",
        reviewed_sha=HEAD_SHA,
        review_round=2,
        lease_expiration=9999.0,
    )
    bundle_builder = Mock()
    bundle_builder.build_and_stage.return_value = _staged_bundle(
        tmp_path, "claim-tok-2"
    )
    executor = Mock()
    executor.execute.return_value = ReviewVerdictPayload(
        verdict="APPROVED",
        summary="Approved despite unresolved finding",
        findings=[],
        prior_resolutions={"F-1": "PARTIALLY_FIXED"},
    )
    submit_review = Mock()

    use_case = RunReviewPassUseCase(
        list_queue=Mock(),
        get_context=get_context,
        claim_review=claim_review,
        submit_review=submit_review,
        bundle_builder=bundle_builder,
        executor=executor,
        resolve_runtime_spec=lambda ctx: RuntimeSpec(
            "claude", "anthropic", "m", "high"
        ),
    )

    with pytest.raises(BusinessRuleError, match="all prior findings fixed"):
        use_case.execute(RunReviewPassInput(task_id="SH-02B-3"))
    submit_review.execute.assert_not_called()


def test_controller_cli_review_once_routes_cleanly(monkeypatch, tmp_path: Path, capsys):
    cfg = tmp_path / "controller.yaml"
    cfg.write_text("version: 1\n", encoding="utf-8")

    resolved = ResolvedControllerSettings(
        app_config=AppConfig(
            pg_runtime_dsn="postgresql+psycopg://user:pass@127.0.0.1/workflow_ci"
        ),
        controller=GitHubSettings(
            app_id=1001,
            installation_id=2002,
            app_slug="controller-app",
            bot_id=3003,
            pem="/tmp/unused.pem",
        ),
        worker=None,
    )
    monkeypatch.setattr(
        controller_cli, "read_controller_config", lambda path, *, mode: resolved
    )

    use_case = Mock()
    use_case.execute.return_value = RunReviewPassOutput(
        reviewed=True,
        task_id="SH-02B-3",
        reviewed_head_sha=HEAD_SHA,
        review_round=1,
        verdict="APPROVED",
        review_id="rev-1",
    )

    @contextmanager
    def fake_compose_review(settings):
        assert settings is resolved
        yield use_case

    monkeypatch.setattr(sys, "argv", ["controller", str(cfg), "--review-once"])
    run_controller_cli(
        compose_ci=Mock(side_effect=AssertionError("should not compose CI")),
        compose_dispatch=Mock(
            side_effect=AssertionError("should not compose dispatch")
        ),
        compose_review=fake_compose_review,
        log_scope=nullcontext,
    )

    out = capsys.readouterr().out
    assert "SH-02B-3" in out
    assert "APPROVED" in out


def test_compose_review_execution_holds_no_db_session_open_during_execution(
    monkeypatch, tmp_path: Path
):
    from agent_workflow.composition import review_deps
    from agent_workflow.infrastructure.config.controller_settings import SystemSettings

    active_sessions = 0
    total_sessions = 0

    class _FakeFactory:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        @contextmanager
        def get_scoped_session(self):
            nonlocal active_sessions, total_sessions
            active_sessions += 1
            total_sessions += 1
            try:
                yield Mock()
            finally:
                active_sessions -= 1

    monkeypatch.setattr(
        review_deps.PostgresFactory,
        "open",
        classmethod(lambda cls, cfg: _FakeFactory()),
    )
    monkeypatch.setattr(
        review_deps.ListReviewQueueUseCase, "execute", lambda self, effort=None: ()
    )

    resolved = ResolvedControllerSettings(
        app_config=AppConfig(
            pg_runtime_dsn="postgresql+psycopg://user:pass@127.0.0.1/workflow_ci",
            system=SystemSettings(
                repository="builacviet/agent-workflow",
                scratch="/tmp/review-scratch",
            ),
        ),
        controller=GitHubSettings(
            app_id=1001,
            installation_id=2002,
            app_slug="controller-app",
            bot_id=3003,
            pem="/tmp/unused.pem",
        ),
        worker=None,
    )

    with review_deps.compose_review_execution(
        resolved, repo_path=tmp_path, environ={}
    ) as use_case:
        # Zero DB sessions held open when yielding to the caller / during Docker execution
        assert active_sessions == 0
        assert total_sessions == 0
        assert use_case._github_publisher is None
        result = use_case.execute()
        assert result == RunReviewPassOutput(reviewed=False)
        assert active_sessions == 0
        assert total_sessions == 1


def test_run_review_pass_publishes_to_github_only_after_db_commit(tmp_path: Path):
    call_order: list[str] = []

    list_queue = Mock()
    list_queue.execute.return_value = (
        ReviewQueueItem(
            task_id="SH-02B-3",
            title="Review Task",
            repository="builacviet/agent-workflow",
            branch="codex/sh-02b-3-tl-reviewer",
            head_sha=HEAD_SHA,
            requested_effort="medium",
            review_round=1,
        ),
    )
    get_context = Mock()
    get_context.execute.return_value = _review_context(review_round=1)
    claim_review = Mock()
    claim_review.execute.return_value = ClaimReviewOutput(
        claim_token="claim-tok-gh",
        task_id="SH-02B-3",
        reviewed_sha=HEAD_SHA,
        review_round=1,
        lease_expiration=9999.0,
    )
    bundle_builder = Mock()
    bundle_builder.build_and_stage.return_value = _staged_bundle(
        tmp_path, "claim-tok-gh"
    )
    executor = Mock()
    executor.execute.return_value = ReviewVerdictPayload(
        verdict="APPROVED",
        summary="Clean implementation.",
        findings=[],
        prior_resolutions={},
    )

    submit_review = Mock()

    def _submit(req):
        call_order.append("submit_review")
        return SubmitReviewOutput(
            task_id="SH-02B-3",
            verdict="APPROVED",
            reviewed_head_sha=HEAD_SHA,
            review_id="rev-200",
            review_round=1,
        )

    submit_review.execute.side_effect = _submit

    pr_number_reader = Mock()

    def _read_pr(task_id: str, head_sha: str) -> int:
        call_order.append("read_pr_number")
        assert task_id == "SH-02B-3"
        assert head_sha == HEAD_SHA
        return 55

    pr_number_reader.read_pr_number.side_effect = _read_pr

    github_publisher = Mock()

    def _publish(req):
        call_order.append("github_publish")
        assert req.pr_number == 55
        assert req.reviewed_head_sha == HEAD_SHA
        assert req.verdict is WorkflowStatus.APPROVED
        return ReviewPublishResult(
            published=True,
            duplicate=False,
            review_id=888,
            html_url="https://github.com/builacviet/agent-workflow/pull/55#pullrequestreview-888",
            state="APPROVED",
        )

    github_publisher.publish.side_effect = _publish

    use_case = RunReviewPassUseCase(
        list_queue=list_queue,
        get_context=get_context,
        claim_review=claim_review,
        submit_review=submit_review,
        bundle_builder=bundle_builder,
        executor=executor,
        resolve_runtime_spec=lambda ctx: RuntimeSpec(
            "claude", "anthropic", "claude-sonnet-4-6", "high"
        ),
        github_publisher=github_publisher,
        pr_number_reader=pr_number_reader,
    )

    output = use_case.execute()
    assert call_order == ["submit_review", "read_pr_number", "github_publish"]
    assert (
        output.github_review_url
        == "https://github.com/builacviet/agent-workflow/pull/55#pullrequestreview-888"
    )


def test_run_review_pass_skips_github_publish_when_pr_missing_or_submit_fails(
    tmp_path: Path,
):
    get_context = Mock()
    get_context.execute.return_value = _review_context(review_round=1)
    claim_review = Mock()
    claim_review.execute.return_value = ClaimReviewOutput(
        claim_token="claim-tok-skip",
        task_id="SH-02B-3",
        reviewed_sha=HEAD_SHA,
        review_round=1,
        lease_expiration=9999.0,
    )
    bundle_builder = Mock()
    bundle_builder.build_and_stage.return_value = _staged_bundle(
        tmp_path, "claim-tok-skip"
    )
    executor = Mock()
    executor.execute.return_value = ReviewVerdictPayload(
        verdict="APPROVED",
        summary="Clean implementation.",
        findings=[],
        prior_resolutions={},
    )
    submit_review = Mock()
    submit_review.execute.return_value = SubmitReviewOutput(
        task_id="SH-02B-3",
        verdict="APPROVED",
        reviewed_head_sha=HEAD_SHA,
        review_id="rev-201",
        review_round=1,
    )
    pr_number_reader = Mock()
    pr_number_reader.read_pr_number.return_value = None
    github_publisher = Mock()

    use_case = RunReviewPassUseCase(
        list_queue=Mock(),
        get_context=get_context,
        claim_review=claim_review,
        submit_review=submit_review,
        bundle_builder=bundle_builder,
        executor=executor,
        resolve_runtime_spec=lambda ctx: RuntimeSpec(
            "claude", "anthropic", "claude-sonnet-4-6", "high"
        ),
        github_publisher=github_publisher,
        pr_number_reader=pr_number_reader,
    )

    output = use_case.execute(RunReviewPassInput(task_id="SH-02B-3"))
    assert output.github_review_url is None
    github_publisher.publish.assert_not_called()

    # If submit_review raises, neither pr_number_reader nor github_publisher is called.
    submit_review.execute.side_effect = RuntimeError("db commit failed")
    pr_number_reader.reset_mock()
    with pytest.raises(RuntimeError, match="db commit failed"):
        use_case.execute(RunReviewPassInput(task_id="SH-02B-3"))
    pr_number_reader.read_pr_number.assert_not_called()
    github_publisher.publish.assert_not_called()


def test_compose_review_execution_wires_optional_github_publisher_when_env_configured(
    monkeypatch, tmp_path: Path
):
    from agent_workflow.composition import review_deps
    from agent_workflow.infrastructure.config.controller_settings import SystemSettings
    from agent_workflow.infrastructure.review.github_publisher import (
        TrustedGitHubReviewPublisher,
    )

    class _FakeFactory:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        @contextmanager
        def get_scoped_session(self):
            yield Mock()

    monkeypatch.setattr(
        review_deps.PostgresFactory,
        "open",
        classmethod(lambda cls, cfg: _FakeFactory()),
    )

    pem_file = tmp_path / "wf-teamlead.pem"
    pem_file.write_text("dummy", encoding="utf-8")

    resolved = ResolvedControllerSettings(
        app_config=AppConfig(
            pg_runtime_dsn="postgresql+psycopg://user:pass@127.0.0.1/workflow_ci",
            system=SystemSettings(
                repository="builacviet/agent-workflow",
                scratch="/tmp/review-scratch",
            ),
        ),
        controller=GitHubSettings(
            app_id=1001,
            installation_id=2002,
            app_slug="controller-app",
            bot_id=3003,
            pem="/tmp/unused.pem",
        ),
        worker=None,
    )

    env = {
        "TECHLEAD_GITHUB_APP_ID": "101",
        "TECHLEAD_GITHUB_INSTALLATION_ID": "202",
        "TECHLEAD_GITHUB_APP_SLUG": "builacviet-wfc-teamlead",
        "TECHLEAD_GITHUB_BOT_ID": "303",
        "TECHLEAD_GITHUB_KEY_FILE": str(pem_file),
    }
    with review_deps.compose_review_execution(
        resolved, repo_path=tmp_path, environ=env
    ) as use_case:
        assert isinstance(use_case._github_publisher, TrustedGitHubReviewPublisher)
        assert use_case._pr_number_reader is not None


def test_load_optional_github_publisher_prefers_identities_techlead_and_falls_back(
    tmp_path: Path,
):
    from agent_workflow.composition import review_deps
    from agent_workflow.infrastructure.config.controller_settings import (
        CredentialSettings,
        IdentitySettings,
        SystemSettings,
    )
    from agent_workflow.infrastructure.review.github_publisher import (
        TrustedGitHubReviewPublisher,
    )

    pem_file = tmp_path / "wf-teamlead.pem"
    pem_file.write_text("dummy", encoding="utf-8")

    cfg_with_tl = AppConfig(
        pg_runtime_dsn="postgresql+psycopg://user:pass@127.0.0.1/workflow_ci",
        system=SystemSettings(
            repository="builacviet/agent-workflow",
            scratch="/tmp/review-scratch",
        ),
        identities=(
            IdentitySettings(
                id="reviewer",
                app_id=1003,
                installation_id=2003,
                app_slug="example-reviewer",
                bot_id=3003,
                credential="reviewer-key",
                access="review",
            ),
        ),
        credentials=(
            CredentialSettings(
                id="reviewer-key",
                kind="github-app",
                env="WFC_REVIEWER_KEY_FILE",
            ),
        ),
    )

    # Configured via identities.reviewer + WFC_REVIEWER_KEY_FILE.
    publisher = review_deps._load_optional_github_publisher(
        {"WFC_REVIEWER_KEY_FILE": str(pem_file)},
        app_config=cfg_with_tl,
    )
    assert isinstance(publisher, TrustedGitHubReviewPublisher)
    assert publisher._config.app_id == 1003
    assert publisher._config.bot_id == 3003
    assert publisher._config.key_file == pem_file

    # Opt-in disabled when WFC_REVIEWER_KEY_FILE is unset/blank.
    assert (
        review_deps._load_optional_github_publisher({}, app_config=cfg_with_tl) is None
    )
    assert (
        review_deps._load_optional_github_publisher(
            {"WFC_REVIEWER_KEY_FILE": ""}, app_config=cfg_with_tl
        )
        is None
    )

    # Fail closed on invalid key path.
    with pytest.raises(
        ValueError, match="Tech Lead GitHub connection disabled or invalid"
    ):
        review_deps._load_optional_github_publisher(
            {"WFC_REVIEWER_KEY_FILE": "relative.pem"},
            app_config=cfg_with_tl,
        )

    # Fallback to legacy TECHLEAD_GITHUB_* when identities.reviewer is absent.
    cfg_without_tl = AppConfig(
        pg_runtime_dsn="postgresql+psycopg://user:pass@127.0.0.1/workflow_ci",
        system=SystemSettings(
            repository="builacviet/agent-workflow",
            scratch="/tmp/review-scratch",
        ),
    )
    fallback_publisher = review_deps._load_optional_github_publisher(
        {
            "TECHLEAD_GITHUB_APP_ID": "101",
            "TECHLEAD_GITHUB_INSTALLATION_ID": "202",
            "TECHLEAD_GITHUB_APP_SLUG": "builacviet-wfc-teamlead",
            "TECHLEAD_GITHUB_BOT_ID": "303",
            "TECHLEAD_GITHUB_KEY_FILE": str(pem_file),
        },
        app_config=cfg_without_tl,
    )
    assert isinstance(fallback_publisher, TrustedGitHubReviewPublisher)
    assert fallback_publisher._config.app_id == 101


def test_validate_verdict_payload_normalizes_blank_and_colliding_finding_ids():
    payload = ReviewVerdictPayload(
        verdict="ESCALATED",
        summary="Found issues.",
        findings=[
            {
                "finding_id": "",
                "severity": "high",
                "acceptance_criterion": "AC-1",
                "file_path": "src/a.py",
                "description": "Blank id",
                "suggested_correction": "Fix A",
                "required_verification": "pytest tests/test_a.py",
            },
            {
                "finding_id": "PRIOR-1",
                "severity": "medium",
                "acceptance_criterion": "AC-2",
                "file_path": "src/b.py",
                "description": "Collides with prior",
                "suggested_correction": "Fix B",
                "required_verification": "pytest tests/test_b.py",
            },
            {
                "finding_id": "F-DUP",
                "severity": "low",
                "acceptance_criterion": "AC-3",
                "file_path": "src/c.py",
                "description": "First F-DUP",
                "suggested_correction": "Fix C",
                "required_verification": "pytest tests/test_c.py",
            },
            {
                "finding_id": "F-DUP",
                "severity": "low",
                "acceptance_criterion": "AC-4",
                "file_path": "src/d.py",
                "description": "Duplicate F-DUP",
                "suggested_correction": "Fix D",
                "required_verification": "pytest tests/test_d.py",
            },
        ],
        prior_resolutions={"PRIOR-1": "FIXED", "TASK-9-R2-2": "FIXED"},
    )

    verdict, _summary, findings, _resolutions = validate_verdict_payload(
        payload,
        review_round=2,
        prior_finding_ids={"PRIOR-1", "TASK-9-R2-2"},
        task_id="TASK-9",
    )

    assert verdict is WorkflowStatus.ESCALATED
    assert [f.finding_id for f in findings] == [
        "TASK-9-R2-1",
        "TASK-9-R2-2-1",
        "F-DUP",
        "TASK-9-R2-4",
    ]
    assert findings[0].description == "Blank id"
    assert findings[1].description == "Collides with prior"
    assert findings[3].description == "Duplicate F-DUP"


def _claimed_use_case_with_expirer(
    tmp_path: Path,
    *,
    resolve_runtime_spec: object,
    executor: Mock,
    attempt_expirer: Mock,
) -> tuple[RunReviewPassUseCase, Mock]:
    queue_item = ReviewQueueItem(
        task_id="SH-02B-3",
        title="Review Task",
        repository="builacviet/agent-workflow",
        branch="codex/sh-02b-3-tl-reviewer",
        head_sha=HEAD_SHA,
        requested_effort="medium",
        review_round=1,
    )
    list_queue = Mock()
    list_queue.execute.return_value = (queue_item,)
    get_context = Mock()
    get_context.execute.return_value = _review_context(review_round=1)
    claim_review = Mock()
    claim_review.execute.return_value = ClaimReviewOutput(
        claim_token="claim-tok-1",
        task_id="SH-02B-3",
        reviewed_sha=HEAD_SHA,
        review_round=1,
        lease_expiration=9999.0,
    )
    bundle_builder = Mock()
    bundle_builder.build_and_stage.return_value = _staged_bundle(
        tmp_path, "claim-tok-1"
    )
    submit_review = Mock()
    use_case = RunReviewPassUseCase(
        list_queue=list_queue,
        get_context=get_context,
        claim_review=claim_review,
        submit_review=submit_review,
        bundle_builder=bundle_builder,
        executor=executor,
        resolve_runtime_spec=resolve_runtime_spec,  # type: ignore[arg-type]
        attempt_expirer=attempt_expirer,
    )
    return use_case, submit_review


@pytest.mark.parametrize(
    "exc_cls",
    [RuntimeAdmissionError, RuntimeContractError, RuntimeExecutionError],
)
@pytest.mark.parametrize("fail_stage", ["resolve_runtime_spec", "executor"])
def test_run_review_pass_expires_attempt_on_typed_runtime_errors(
    tmp_path: Path,
    exc_cls: type[Exception],
    fail_stage: str,
) -> None:
    expected_exc = exc_cls("synthetic runtime failure")
    executor = Mock()
    attempt_expirer = Mock()
    if fail_stage == "resolve_runtime_spec":

        def resolve_spec(_ctx: GetReviewContextOutput) -> RuntimeSpec:
            raise expected_exc

    else:
        spec = RuntimeSpec("agy", "google", "gemini-4-neon-medium", "medium")

        def resolve_spec(_ctx: GetReviewContextOutput) -> RuntimeSpec:
            return spec

        executor.execute.side_effect = expected_exc

    use_case, submit_review = _claimed_use_case_with_expirer(
        tmp_path,
        resolve_runtime_spec=resolve_spec,
        executor=executor,
        attempt_expirer=attempt_expirer,
    )

    with pytest.raises(exc_cls) as raised:
        use_case.execute()

    assert raised.value is expected_exc
    attempt_expirer.expire_attempt.assert_called_once_with("claim-tok-1")
    submit_review.execute.assert_not_called()
    if fail_stage == "resolve_runtime_spec":
        executor.execute.assert_not_called()


@pytest.mark.parametrize("exc_cls", [RuntimeError, PersistenceUnavailableError])
@pytest.mark.parametrize("fail_stage", ["resolve_runtime_spec", "executor"])
def test_run_review_pass_does_not_expire_attempt_on_non_runtime_errors(
    tmp_path: Path,
    exc_cls: type[Exception],
    fail_stage: str,
) -> None:
    expected_exc = exc_cls("unexpected failure")
    executor = Mock()
    attempt_expirer = Mock()
    if fail_stage == "resolve_runtime_spec":

        def resolve_spec(_ctx: GetReviewContextOutput) -> RuntimeSpec:
            raise expected_exc

    else:
        spec = RuntimeSpec("agy", "google", "gemini-4-neon-medium", "medium")

        def resolve_spec(_ctx: GetReviewContextOutput) -> RuntimeSpec:
            return spec

        executor.execute.side_effect = expected_exc

    use_case, submit_review = _claimed_use_case_with_expirer(
        tmp_path,
        resolve_runtime_spec=resolve_spec,
        executor=executor,
        attempt_expirer=attempt_expirer,
    )

    with pytest.raises(exc_cls) as raised:
        use_case.execute()

    assert raised.value is expected_exc
    attempt_expirer.expire_attempt.assert_not_called()
    submit_review.execute.assert_not_called()


def test_run_review_pass_best_effort_expire_still_raises_original_error(
    tmp_path: Path,
) -> None:
    expected_exc = RuntimeExecutionError("agy failed")
    executor = Mock()
    executor.execute.side_effect = expected_exc
    attempt_expirer = Mock()
    attempt_expirer.expire_attempt.side_effect = PersistenceUnavailableError("db down")
    spec = RuntimeSpec("agy", "google", "gemini-4-neon-medium", "medium")

    use_case, _ = _claimed_use_case_with_expirer(
        tmp_path,
        resolve_runtime_spec=lambda _ctx: spec,
        executor=executor,
        attempt_expirer=attempt_expirer,
    )

    with pytest.raises(RuntimeExecutionError) as raised:
        use_case.execute()

    assert raised.value is expected_exc
    attempt_expirer.expire_attempt.assert_called_once_with("claim-tok-1")


def test_postgres_review_lease_repository_expire_attempt_transitions_active_claim() -> (
    None
):
    from types import SimpleNamespace

    from agent_workflow.domain.review.events import ReviewEventAction
    from agent_workflow.infrastructure.database.repositories.review_lease_repository import (
        PostgresReviewLeaseRepository,
    )

    session = Mock()
    task_id_result = Mock()
    task_id_result.scalar_one_or_none.return_value = "SH-04E-8"
    task_row_result = Mock()
    task_row_result.one_or_none.return_value = SimpleNamespace(
        task_id="SH-04E-8",
        current_head_sha=HEAD_SHA,
        status=WorkflowStatus.IN_REVIEW,
    )
    expired_result = Mock()
    expired_result.scalar_one_or_none.return_value = "claim-tok-1"
    session.execute.side_effect = [task_id_result, task_row_result, expired_result]

    repo = PostgresReviewLeaseRepository(session)
    repo.record_transition = Mock()  # type: ignore[method-assign]

    assert repo.expire_attempt("claim-tok-1", now=1234.5) is True
    repo.record_transition.assert_called_once()
    transition = repo.record_transition.call_args.args[0]
    assert transition.task.task_id == "SH-04E-8"
    assert transition.next_status is WorkflowStatus.READY_IN_REVIEW
    assert transition.action is ReviewEventAction.LEASE_EXPIRED
    assert transition.timestamp == 1234.5


def test_postgres_review_lease_repository_expire_attempt_skips_inactive_or_non_in_review() -> (
    None
):
    from types import SimpleNamespace

    from agent_workflow.infrastructure.database.repositories.review_lease_repository import (
        PostgresReviewLeaseRepository,
    )

    # Case 1: claim_token not found
    session_missing = Mock()
    missing_result = Mock()
    missing_result.scalar_one_or_none.return_value = None
    session_missing.execute.return_value = missing_result
    repo_missing = PostgresReviewLeaseRepository(session_missing)
    repo_missing.record_transition = Mock()  # type: ignore[method-assign]
    assert repo_missing.expire_attempt("missing-tok", now=100.0) is False
    repo_missing.record_transition.assert_not_called()

    # Case 2: attempt already expired/submitted
    session_inactive = Mock()
    task_id_res = Mock()
    task_id_res.scalar_one_or_none.return_value = "SH-04E-8"
    task_res = Mock()
    task_res.one_or_none.return_value = SimpleNamespace(
        task_id="SH-04E-8",
        current_head_sha=HEAD_SHA,
        status=WorkflowStatus.IN_REVIEW,
    )
    not_active_res = Mock()
    not_active_res.scalar_one_or_none.return_value = None
    session_inactive.execute.side_effect = [task_id_res, task_res, not_active_res]
    repo_inactive = PostgresReviewLeaseRepository(session_inactive)
    repo_inactive.record_transition = Mock()  # type: ignore[method-assign]
    assert repo_inactive.expire_attempt("claim-tok-1", now=100.0) is False
    repo_inactive.record_transition.assert_not_called()

    # Case 3: attempt ACTIVE->EXPIRED, but task is already READY_IN_REVIEW
    session_other_status = Mock()
    task_id_res2 = Mock()
    task_id_res2.scalar_one_or_none.return_value = "SH-04E-8"
    task_res2 = Mock()
    task_res2.one_or_none.return_value = SimpleNamespace(
        task_id="SH-04E-8",
        current_head_sha=HEAD_SHA,
        status=WorkflowStatus.READY_IN_REVIEW,
    )
    active_res2 = Mock()
    active_res2.scalar_one_or_none.return_value = "claim-tok-1"
    session_other_status.execute.side_effect = [task_id_res2, task_res2, active_res2]
    repo_other = PostgresReviewLeaseRepository(session_other_status)
    repo_other.record_transition = Mock()  # type: ignore[method-assign]
    assert repo_other.expire_attempt("claim-tok-1", now=100.0) is True
    repo_other.record_transition.assert_not_called()
