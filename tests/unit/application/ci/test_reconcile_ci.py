"""Reconcile CI inbound events without trusting webhook verdicts."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from agent_workflow.application.ci.dtos import CiTrackedTaskSnapshot
from agent_workflow.application.ci.use_cases import reconcile_ci
from agent_workflow.application.ci.use_cases.reconcile_ci import ReconcileCiUseCase
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.domain.ci_evidence import PrClosureTarget, WebhookNotification
from agent_workflow.domain.states import WorkflowStatus

REPO = "builacviet/agent-workflow"
HEAD = "a" * 40
MERGE_SHA = "b" * 40
DELIVERY = "12345678-1234-1234-1234-123456789abc"


@pytest.fixture
def reconciliation():
    reader = Mock()
    reader.pending_events.return_value = [
        WebhookNotification(DELIVERY, "workflow_run", "completed", REPO, 17, 44, HEAD)
    ]
    reader.tracked.return_value = (
        CiTrackedTaskSnapshot("task-1", 21, HEAD, "BLOCKED", 0),
    )
    reader.previous_failure.return_value = False
    reader.pr_closure_targets.return_value = ()
    checks = Mock(installation_id=17)
    recorder, acknowledger, leadership = Mock(), Mock(), Mock()
    scope_events = []

    @contextmanager
    def acquired_scope():
        scope_events.append("enter")
        try:
            yield
        finally:
            scope_events.append("exit")

    leadership.acquired_scope.side_effect = acquired_scope
    effects = Mock()
    effects.attach_mock(leadership.require_owner, "require_owner")
    effects.attach_mock(recorder.execute, "record")
    effects.attach_mock(acknowledger.execute, "acknowledge")
    use_case = ReconcileCiUseCase(
        reader,
        checks,
        recorder=recorder,
        acknowledger=acknowledger,
        leadership=leadership,
        installation_id=17,
    )
    return SimpleNamespace(
        reader=reader,
        checks=checks,
        recorder=recorder,
        acknowledger=acknowledger,
        effects=effects,
        use_case=use_case,
        leadership=leadership,
        scope_events=scope_events,
    )


def test_invalid_signed_notification_rejects_without_acking(reconciliation):
    reconciliation.reader.pending_events.return_value = [
        WebhookNotification(
            "12345678-1234-1234-1234-123456789abc",
            "workflow_run",
            "completed",
            "other/repo",
            17,
            44,
            HEAD,
        )
    ]
    with pytest.raises(
        InvalidApplicationRequestError, match="incompatible notification"
    ):
        reconciliation.use_case.execute()
    assert reconciliation.effects.mock_calls == []
    assert reconciliation.scope_events == ["enter", "exit"]


@pytest.mark.parametrize("operation", ["record", "acknowledge"])
def test_write_exception_propagates_and_releases_pass_scope(
    monkeypatch, reconciliation, operation
):
    evidence = Mock(verdict="SUCCESS")
    monkeypatch.setattr(reconcile_ci, "verify_ci", Mock(return_value=evidence))
    target = (
        reconciliation.recorder.execute
        if operation == "record"
        else reconciliation.acknowledger.execute
    )
    target.side_effect = RuntimeError(f"{operation} failed")

    with pytest.raises(RuntimeError, match=f"{operation} failed"):
        reconciliation.use_case.execute()

    target.assert_called_once()
    assert reconciliation.scope_events == ["enter", "exit"]


def test_each_execute_call_acquires_a_fresh_pass_scope(reconciliation):
    reconciliation.reader.pending_events.return_value = []
    reconciliation.reader.tracked.return_value = ()

    assert reconciliation.use_case.execute() == ()
    assert reconciliation.use_case.execute(startup=True) == ()

    assert reconciliation.scope_events == ["enter", "exit", "enter", "exit"]


def test_no_due_pr_or_pending_event_does_not_poll_checks(reconciliation):
    reconciliation.reader.pending_events.return_value = []
    assert reconciliation.use_case.execute() == ()
    reconciliation.checks.get_pull_request.assert_not_called()
    reconciliation.checks.list_check_runs.assert_not_called()
    assert reconciliation.effects.mock_calls == []
    assert reconciliation.scope_events == ["enter", "exit"]


def test_github_unavailable_records_blocked_and_retains_pending_event(reconciliation):
    reconciliation.checks.get_pull_request.side_effect = OSError("offline")

    result = reconciliation.use_case.execute()
    assert len(result) == 1 and result[0].verdict == "BLOCKED"
    assert result[0].reason == "GITHUB_READ_UNAVAILABLE"
    assert reconciliation.effects.mock_calls == [
        call.require_owner(),
        call.record(result[0]),
        call.require_owner(),
    ]
    assert reconciliation.scope_events == ["enter", "exit"]


def test_leadership_loss_is_never_recorded_as_github_api_unavailable(reconciliation):
    reconciliation.checks.get_pull_request.side_effect = PermissionError(
        "leadership lost"
    )

    with pytest.raises(PermissionError, match="leadership lost"):
        reconciliation.use_case.execute()

    assert reconciliation.effects.mock_calls == []
    assert reconciliation.scope_events == ["enter", "exit"]


@pytest.mark.parametrize("verdict", ["SUCCESS", "FAILURE"])
def test_terminal_reconciliation_calls_both_use_cases_under_ownership(
    monkeypatch, reconciliation, verdict
):
    evidence = Mock(verdict=verdict)
    monkeypatch.setattr(reconcile_ci, "verify_ci", Mock(return_value=evidence))

    assert reconciliation.use_case.execute() == (evidence,)
    assert reconciliation.effects.mock_calls == [
        call.require_owner(),
        call.record(evidence),
        call.require_owner(),
        call.require_owner(),
        call.acknowledge(DELIVERY),
        call.require_owner(),
    ]
    assert reconciliation.scope_events == ["enter", "exit"]


@pytest.mark.parametrize(
    ("successful_checks", "last_call"),
    [(0, 1), (1, 3), (2, 4), (3, 6)],
    ids=["before-record", "after-record", "before-ack", "after-ack"],
)
def test_ownership_loss_stops_at_the_failing_write_boundary(
    monkeypatch, reconciliation, successful_checks, last_call
):
    evidence = Mock(verdict="SUCCESS")
    monkeypatch.setattr(reconcile_ci, "verify_ci", Mock(return_value=evidence))
    reconciliation.effects.require_owner.side_effect = [None] * successful_checks + [
        PermissionError("leadership lost")
    ]

    with pytest.raises(PermissionError, match="leadership lost"):
        reconciliation.use_case.execute()

    assert (
        reconciliation.effects.mock_calls
        == [
            call.require_owner(),
            call.record(evidence),
            call.require_owner(),
            call.require_owner(),
            call.acknowledge(DELIVERY),
            call.require_owner(),
        ][:last_call]
    )
    assert reconciliation.scope_events == ["enter", "exit"]


@pytest.fixture
def closure(reconciliation):
    target = PrClosureTarget("task-1", 21, HEAD, "codex/task-1")
    reconciliation.reader.pr_closure_targets.side_effect = lambda numbers, after, due: (
        (target,)
        if numbers is not None or not reconciliation.reader.pending_events.return_value
        else ()
    )
    reconciliation.reader.pending_events.return_value = [
        WebhookNotification(DELIVERY, "pull_request", "closed", REPO, 17, 21, HEAD)
    ]
    reconciliation.reader.tracked.return_value = ()
    reconciliation.recorder.record_pr_closure.return_value = True
    reconciliation.recorder.record_pr_open.return_value = True
    response = {
        "number": 21,
        "state": "closed",
        "merged": True,
        "merge_commit_sha": MERGE_SHA,
        "base": {"ref": "main", "repo": {"full_name": REPO}},
        "head": {"sha": HEAD, "ref": target.branch, "repo": {"full_name": REPO}},
    }
    reconciliation.checks.get_pull_request.return_value = response
    return reconciliation, target, response


@pytest.mark.parametrize(
    ("merged", "status", "expected_merge_sha"),
    [
        (True, WorkflowStatus.MERGED, MERGE_SHA),
        (False, WorkflowStatus.CANCELLED, None),
    ],
)
def test_closed_event_requires_fresh_api_state_and_records_before_ack(
    closure, merged, status, expected_merge_sha
):
    ctx, target, response = closure
    response["merged"] = merged
    if not merged:
        response["merge_commit_sha"] = None
    assert ctx.use_case.execute() == ()
    ctx.recorder.record_pr_closure.assert_called_once_with(
        target, status, merge_commit_sha=expected_merge_sha
    )
    ctx.acknowledger.execute.assert_called_once_with(DELIVERY)
    ctx.checks.list_check_runs.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "offline",
        "stale-head",
        "wrong-pr",
        "wrong-base",
        "wrong-repo",
        "malformed",
        "missing-merge-sha",
        "null-merge-sha",
        "invalid-merge-sha",
        "uppercase-merge-sha",
        "raced-binding",
    ],
)
def test_unverified_closure_retains_delivery(closure, case):
    ctx, _, response = closure
    if case == "offline":
        ctx.checks.get_pull_request.side_effect = OSError("offline")
    elif case == "stale-head":
        response["head"]["sha"] = "b" * 40
    elif case == "wrong-pr":
        response["number"] = 99
    elif case == "wrong-base":
        response["base"]["ref"] = "other"
    elif case == "wrong-repo":
        response["head"]["repo"]["full_name"] = "other/repo"
    elif case == "malformed":
        response["merged"] = "true"
    elif case == "missing-merge-sha":
        del response["merge_commit_sha"]
    elif case == "null-merge-sha":
        response["merge_commit_sha"] = None
    elif case == "invalid-merge-sha":
        response["merge_commit_sha"] = "not-a-40-hex-sha"
    elif case == "uppercase-merge-sha":
        response["merge_commit_sha"] = "B" * 40
    else:
        ctx.recorder.record_pr_closure.return_value = False
    assert ctx.use_case.execute() == ()
    ctx.acknowledger.execute.assert_not_called()
    if case != "raced-binding":
        ctx.recorder.record_pr_closure.assert_not_called()


def test_reopened_pr_is_not_cancelled_by_stale_delivery(closure):
    ctx, _, response = closure
    response.update(state="open", merged=False)
    assert ctx.use_case.execute() == ()
    ctx.recorder.record_pr_closure.assert_not_called()
    ctx.acknowledger.execute.assert_called_once_with(DELIVERY)


def test_startup_reconciles_missing_webhook_and_retries_unavailable_api(closure):
    ctx, target, _ = closure
    ctx.reader.pending_events.return_value = []
    ctx.checks.get_pull_request.side_effect = [
        OSError("offline"),
        ctx.checks.get_pull_request.return_value,
    ]
    assert ctx.use_case.execute(startup=True) == ()
    ctx.recorder.record_pr_closure.assert_not_called()
    assert ctx.use_case.execute() == ()
    ctx.recorder.record_pr_closure.assert_called_once_with(
        target, WorkflowStatus.MERGED, merge_commit_sha=MERGE_SHA
    )
    ctx.acknowledger.execute.assert_not_called()


def test_periodic_pr_reconcile_recovers_missed_webhook_without_ci_polling(closure):
    ctx, target, _ = closure
    ctx.reader.pending_events.return_value = []
    assert ctx.use_case.pr_reconciliation_interval_seconds == 240
    assert ctx.use_case.execute() == ()
    ctx.recorder.record_pr_closure.assert_called_once_with(
        target, WorkflowStatus.MERGED, merge_commit_sha=MERGE_SHA
    )
    ctx.checks.list_check_runs.assert_not_called()
    ctx.acknowledger.execute.assert_not_called()


def test_periodic_pr_reconcile_uses_configured_bounded_cadence(
    reconciliation, monkeypatch
):
    ctx = reconciliation
    ctx.reader.pending_events.return_value = []
    use_case = ReconcileCiUseCase(
        ctx.reader,
        ctx.checks,
        recorder=ctx.recorder,
        acknowledger=ctx.acknowledger,
        leadership=ctx.leadership,
        installation_id=17,
        pr_reconciliation_interval_seconds=180,
    )
    due_values = []
    ctx.reader.pr_closure_targets.side_effect = lambda _numbers, _after, due: (
        due_values.append(due) or ()
    )
    monkeypatch.setattr(reconcile_ci.time, "time", lambda: 1000)

    use_case.execute()

    assert due_values == [820]


@pytest.mark.parametrize("interval", [179, 301, True, float("nan")])
def test_pr_reconciliation_interval_rejects_invalid_values(reconciliation, interval):
    ctx = reconciliation
    with pytest.raises(InvalidApplicationRequestError):
        ReconcileCiUseCase(
            ctx.reader,
            ctx.checks,
            recorder=ctx.recorder,
            acknowledger=ctx.acknowledger,
            leadership=ctx.leadership,
            installation_id=17,
            pr_reconciliation_interval_seconds=interval,
        )


@pytest.mark.parametrize("ready", [False, True])
def test_queued_preflight_avoids_unnecessary_main_head_reads(reconciliation, ready):
    ctx = reconciliation
    ctx.reader.pending_events.return_value = []
    ctx.recorder.has_ready_queued_task.return_value = ready
    ctx.checks.get_main_head_sha.return_value = HEAD
    assert ctx.use_case.execute() == ()
    if ready:
        ctx.checks.get_main_head_sha.assert_called_once_with(REPO)
        ctx.recorder.promote_ready_queued_task.assert_called_once_with(HEAD)
    else:
        ctx.checks.get_main_head_sha.assert_not_called()
        ctx.recorder.promote_ready_queued_task.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [OSError("token=secret-value"), RuntimeError("secret-value"), "invalid", None],
)
def test_main_head_failure_retains_queue_without_crashing_watch(
    reconciliation, caplog, failure
):
    ctx = reconciliation
    ctx.reader.pending_events.return_value = []
    ctx.recorder.has_ready_queued_task.return_value = True
    if isinstance(failure, Exception):
        ctx.checks.get_main_head_sha.side_effect = failure
    else:
        ctx.checks.get_main_head_sha.return_value = failure
    assert ctx.use_case.execute() == ()
    ctx.recorder.promote_ready_queued_task.assert_not_called()
    assert "queued_main_head_unavailable" in caplog.text
    assert "secret-value" not in caplog.text


def test_queued_preflight_runs_after_merge_promotes_children(closure):
    ctx, _, _ = closure
    order = []
    ctx.recorder.record_pr_closure.side_effect = lambda *a, **kw: (
        order.append("merge") or True
    )
    ctx.recorder.has_ready_queued_task.side_effect = lambda: (
        order.append("preflight") or False
    )
    ctx.use_case.execute()
    assert order == ["merge", "preflight"]


def test_main_head_leadership_loss_aborts_without_promotion(reconciliation):
    ctx = reconciliation
    ctx.reader.pending_events.return_value = []
    ctx.recorder.has_ready_queued_task.return_value = True
    ctx.checks.get_main_head_sha.side_effect = PermissionError("lost")
    with pytest.raises(PermissionError):
        ctx.use_case.execute()
    ctx.recorder.promote_ready_queued_task.assert_not_called()
