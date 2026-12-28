from dataclasses import FrozenInstanceError, replace
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.dispatch.run_dispatch_pass import (
    DispatchBlockedNotice,
    RunDispatchPassUseCase,
)
from agent_workflow.application.exceptions import (
    DispatchCleanupUnconfirmedError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.budget import operation_timeout
from agent_workflow.contracts import budget
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.exceptions import BusinessRuleError

BASE = "a" * 40
HEAD = "b" * 40


@pytest.fixture
def ports():
    effects = Mock()
    effects.leadership.try_acquire.return_value = True
    effects.leadership.is_held.return_value = True
    effects.dispatch.claim.return_value = DispatchClaim(
        dispatch_id="pass",
        task_id="T",
        input_sha=HEAD,
        deadline=9_999_999_999.0,
        round_number=1,
        identity=DispatchIdentity(1, 2, "fixture-app", 123),
    )
    effects.assignment.get_coder_assignment.return_value = {
        "task_id": "T",
        "status": "CHANGES_REQUESTED",
        "completed_review_rounds": 1,
        "base_sha": BASE,
        "current_head_sha": HEAD,
    }
    effects.agent_execution.execute.return_value = SimpleNamespace(head_sha=HEAD)
    return effects


def use_case(ports):
    return RunDispatchPassUseCase(
        ports.leadership,
        ports.dispatch,
        ports.assignment,
        ports.agent_execution,
    )


def test_success_fences_each_effect_and_cleans_up_before_release(ports):
    claim = ports.dispatch.claim.return_value
    assignment = ports.assignment.get_coder_assignment.return_value
    with pytest.raises(FrozenInstanceError):
        claim.task_id = "OTHER"
    guards = []

    def worker(actual_claim, actual_assignment, guard):
        assert actual_claim is claim
        assert actual_assignment is assignment
        guards.append(guard)
        guard()
        return ports.agent_execution.execute.return_value

    ports.agent_execution.execute.side_effect = worker
    assert use_case(ports).execute({"T"}, 60)

    owner = call.leadership.is_held()
    assert ports.mock_calls == [
        call.leadership.try_acquire(),
        owner,
        call.dispatch.claim({"T"}, 60, track_pre_launch=True),
        owner,
        owner,
        call.assignment.get_coder_assignment("T"),
        owner,
        owner,
        call.agent_execution.execute(claim, assignment, guards[0]),
        owner,  # The Worker uses its raising guard for its own effects.
        owner,
        owner,
        call.dispatch.finish("pass", HEAD),
        owner,
        owner,
        call.agent_execution.release_engine(
            "pass", ports.agent_execution.execute.return_value
        ),
        owner,
        call.leadership.release(),
    ]


def test_dynamic_db_mode_accepts_none_task_ids_and_validates_assignment_task_id(ports):
    assert use_case(ports).execute(None, 60)
    ports.dispatch.claim.assert_called_once_with(None, 60, track_pre_launch=True)
    ports.assignment.get_coder_assignment.assert_called_once_with("T")
    ports.dispatch.finish.assert_called_once_with("pass", HEAD)


def test_active_claim_accepts_in_progress_assignment(ports):
    ports.assignment.get_coder_assignment.return_value["status"] = "IN_PROGRESS"
    assert use_case(ports).execute({"T"}, 60)
    ports.agent_execution.execute.assert_called_once()
    ports.dispatch.finish.assert_called_once_with("pass", HEAD)


def test_dynamic_db_mode_blocks_mismatched_assignment_task_id(ports):
    ports.assignment.get_coder_assignment.return_value["task_id"] = "OTHER"
    with pytest.raises(
        RuntimeContractError, match="dispatch outside exact task allowlist"
    ):
        use_case(ports).execute(None, 60)
    ports.agent_execution.execute.assert_not_called()
    ports.dispatch.block.assert_called_once_with(
        "pass",
        "stage=unknown error=RuntimeContractError: dispatch outside exact task allowlist",
        pre_publish=True,
        error_code="UNKNOWN_ERROR",
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("completed_review_rounds", 0),
        ("status", "IN_REVIEW"),
        ("current_head_sha", BASE),
        ("current_head_sha", None),
    ],
)
def test_stale_assignment_blocks_without_worker_or_cleanup(ports, field, value):
    ports.assignment.get_coder_assignment.return_value[field] = value

    with pytest.raises(BusinessRuleError, match="assignment changed"):
        use_case(ports).execute({"T"})

    ports.agent_execution.execute.assert_not_called()
    ports.dispatch.finish.assert_not_called()
    ports.agent_execution.release_engine.assert_not_called()
    ports.dispatch.block.assert_called_once_with(
        "pass",
        "stage=unknown error=BusinessRuleError",
        pre_publish=True,
        error_code="UNKNOWN_ERROR",
    )
    ports.leadership.release.assert_called_once()


@pytest.mark.parametrize(
    ("task_ids", "assignment_task_id"),
    [({"t", "T-other"}, "T"), ({"T"}, "OTHER"), ({"T"}, None)],
    ids=["outside-exact-allowlist", "mismatched-assignment", "missing-assignment-task"],
)
def test_ineligible_task_blocks_before_worker_callback(
    ports, task_ids, assignment_task_id
):
    assignment = ports.assignment.get_coder_assignment.return_value
    if assignment_task_id is None:
        del assignment["task_id"]
    else:
        assignment["task_id"] = assignment_task_id

    with pytest.raises(
        RuntimeContractError, match="dispatch outside exact task allowlist"
    ):
        use_case(ports).execute(task_ids)

    ports.dispatch.claim.assert_called_once_with(task_ids, 1800, track_pre_launch=True)
    ports.assignment.get_coder_assignment.assert_called_once_with("T")
    ports.agent_execution.execute.assert_not_called()
    ports.dispatch.finish.assert_not_called()
    ports.agent_execution.release_engine.assert_not_called()
    ports.dispatch.block.assert_called_once_with(
        "pass",
        "stage=unknown error=RuntimeContractError: dispatch outside exact task allowlist",
        pre_publish=True,
        error_code="UNKNOWN_ERROR",
    )
    ports.leadership.release.assert_called_once()


def test_expired_claim_stops_before_assignment_and_releases_budget(ports):
    ports.dispatch.claim.return_value = replace(
        ports.dispatch.claim.return_value, deadline=0.0
    )

    with pytest.raises(TimeoutError, match="dispatch deadline exceeded"):
        use_case(ports).execute({"T"})

    ports.assignment.get_coder_assignment.assert_not_called()
    ports.agent_execution.execute.assert_not_called()
    ports.dispatch.finish.assert_not_called()
    ports.agent_execution.release_engine.assert_not_called()
    ports.dispatch.block.assert_called_once_with(
        "pass",
        "stage=unknown error=TimeoutError",
        pre_publish=True,
        error_code="WORKER_TIMEOUT",
    )
    ports.leadership.release.assert_called_once()
    assert operation_timeout(10.0) == 10.0


def test_worker_deadline_allows_cleanup_and_blocks_before_release(ports, monkeypatch):
    clock = SimpleNamespace(wall=100.0, monotonic=10.0)
    monkeypatch.setattr(
        budget,
        "time",
        SimpleNamespace(time=lambda: clock.wall, monotonic=lambda: clock.monotonic),
    )
    ports.dispatch.claim.return_value = replace(
        ports.dispatch.claim.return_value, deadline=105.0
    )

    def worker(*_):
        assert operation_timeout(10.0) == 5.0
        clock.monotonic += 6.0
        try:
            budget.check_deadline()
        finally:
            with budget.cleanup_budget():
                assert operation_timeout(10.0) == 10.0
                ports.worker_cleanup()

    ports.agent_execution.execute.side_effect = worker
    with pytest.raises(TimeoutError, match="dispatch deadline exceeded"):
        use_case(ports).execute({"T"})

    ports.dispatch.finish.assert_not_called()
    ports.agent_execution.release_engine.assert_not_called()
    assert ports.mock_calls[-6:] == [
        call.worker_cleanup(),
        call.leadership.is_held(),
        call.leadership.is_held(),
        call.dispatch.block(
            "pass",
            "stage=unknown error=TimeoutError",
            error_code="WORKER_TIMEOUT",
        ),
        call.leadership.is_held(),
        call.leadership.release(),
    ]
    assert operation_timeout(10.0) == 10.0


@pytest.mark.parametrize("lost_before_block", [True, False])
def test_failed_worker_fences_block_and_releases(ports, lost_before_block):
    def fail(*_):
        ports.leadership.is_held.side_effect = [True, not lost_before_block, False]
        raise RuntimeError("Worker failed")

    ports.agent_execution.execute.side_effect = fail
    with pytest.raises(PermissionError, match="leadership lost"):
        use_case(ports).execute({"T"})

    if lost_before_block:
        ports.dispatch.block.assert_not_called()
    else:
        ports.dispatch.block.assert_called_once_with(
            "pass",
            "stage=unknown error=RuntimeError",
            error_code="UNKNOWN_ERROR",
        )
    ports.dispatch.finish.assert_not_called()
    ports.agent_execution.release_engine.assert_not_called()
    ports.leadership.release.assert_called_once()


def test_lost_owner_leaves_active_claim_for_reconciliation(ports):
    def worker(*_):
        ports.leadership.is_held.return_value = False
        return ports.agent_execution.execute.return_value

    ports.agent_execution.execute.side_effect = worker
    with pytest.raises(PermissionError, match="reconcile in-flight work"):
        use_case(ports).execute({"T"})

    ports.dispatch.block.assert_not_called()
    ports.dispatch.finish.assert_not_called()
    ports.agent_execution.release_engine.assert_not_called()
    ports.leadership.release.assert_called_once()

    # A fresh owner sees no available claim while the ledger retains the slot.
    successor = Mock()
    successor.try_acquire.return_value = True
    successor.is_held.return_value = True
    ports.dispatch.claim.return_value = None
    assert not RunDispatchPassUseCase(
        successor,
        ports.dispatch,
        ports.assignment,
        ports.agent_execution,
    ).execute({"T"})
    successor.release.assert_called_once()
    ports.agent_execution.execute.assert_called_once()
    ports.dispatch.block.assert_not_called()
    ports.dispatch.finish.assert_not_called()
    ports.agent_execution.release_engine.assert_not_called()


@pytest.mark.parametrize("lost_before_cleanup", [True, False])
def test_cleanup_fence_never_rewrites_committed_finish(ports, lost_before_cleanup):
    def finish(*_):
        ports.leadership.is_held.side_effect = [True, not lost_before_cleanup, False]

    ports.dispatch.finish.side_effect = finish
    with pytest.raises(DispatchCleanupUnconfirmedError, match="reconcile engine pin"):
        use_case(ports).execute({"T"})

    ports.dispatch.finish.assert_called_once_with("pass", HEAD)
    if lost_before_cleanup:
        ports.agent_execution.release_engine.assert_not_called()
    else:
        ports.agent_execution.release_engine.assert_called_once_with(
            "pass", ports.agent_execution.execute.return_value
        )
    ports.dispatch.block.assert_not_called()
    ports.leadership.release.assert_called_once()


def test_block_receives_bounded_sanitized_stage_and_error_detail(ports):
    def fail(*_):
        err = RuntimeExecutionError(
            "Bearer topsecret-jwt sk-abc123 AIzaSySecretKey123 "
            "postgresql://u:p@db.internal/app GEMINI_API_KEY=rawsecret "
            "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY----- " + ("x" * 400)
        )
        err.dispatch_stage = "code"
        raise err

    ports.agent_execution.execute.side_effect = fail
    with pytest.raises(RuntimeExecutionError):
        use_case(ports).execute({"T"})

    ports.dispatch.block.assert_called_once()
    dispatch_id, detail = ports.dispatch.block.call_args.args
    assert dispatch_id == "pass"
    assert isinstance(detail, str)
    assert detail.startswith("stage=code error=RuntimeExecutionError: ")
    assert len(detail) <= 350
    for leaked in (
        "topsecret-jwt",
        "sk-abc123",
        "AIzaSySecretKey123",
        "postgresql://",
        "rawsecret",
        "BEGIN PRIVATE KEY",
    ):
        assert leaked not in detail


def test_block_omits_summary_for_non_runtime_exceptions(ports):
    ports.agent_execution.execute.side_effect = ValueError("sensitive-payload")
    with pytest.raises(ValueError, match="sensitive-payload"):
        use_case(ports).execute({"T"})

    ports.dispatch.block.assert_called_once_with(
        "pass",
        "stage=unknown error=ValueError",
        error_code="UNKNOWN_ERROR",
    )


def test_block_still_runs_when_diagnostic_formatting_fails(ports, monkeypatch):
    from agent_workflow.application.dispatch import run_dispatch_pass

    monkeypatch.setattr(
        run_dispatch_pass,
        "_format_block_detail",
        Mock(side_effect=RuntimeError("formatter crashed")),
    )
    ports.agent_execution.execute.side_effect = RuntimeError("worker crashed")

    with pytest.raises(RuntimeError, match="worker crashed"):
        use_case(ports).execute({"T"})

    ports.dispatch.block.assert_called_once_with(
        "pass", None, error_code="UNKNOWN_ERROR"
    )
    ports.leadership.release.assert_called_once()


def test_block_falls_back_for_legacy_single_arg_dispatch_double(ports):
    blocked_ids: list[str] = []

    def legacy_block(dispatch_id):
        blocked_ids.append(dispatch_id)

    ports.dispatch.block.side_effect = legacy_block
    ports.agent_execution.execute.side_effect = RuntimeError("worker crashed")

    with pytest.raises(RuntimeError, match="worker crashed"):
        use_case(ports).execute({"T"})

    assert blocked_ids == ["pass"]
    ports.leadership.release.assert_called_once()


@pytest.mark.parametrize("stage", ["preflight", "prepare", "code", "test"])
def test_pre_publish_worker_failure_marks_pre_publish_blocked(ports, stage):
    failure = RuntimeExecutionError("worker failed")
    failure.dispatch_stage = stage
    ports.agent_execution.execute.side_effect = failure

    with pytest.raises(RuntimeExecutionError) as raised:
        use_case(ports).execute({"T"})

    assert raised.value is failure
    assert failure.dispatch_blocked_notice == DispatchBlockedNotice(
        task_id="T",
        dispatch_id="pass",
        status="PRE_PUBLISH_BLOCKED",
        slot_released=True,
    )
    expected_code = "PREPARE_GIT_FAILED" if stage == "prepare" else "UNKNOWN_ERROR"
    ports.dispatch.block.assert_called_once_with(
        "pass",
        f"stage={stage} error=RuntimeExecutionError: worker failed",
        pre_publish=True,
        error_code=expected_code,
    )
    ports.dispatch.finish.assert_not_called()
    ports.leadership.release.assert_called_once()


def test_pre_launch_assignment_failure_marks_pre_publish_blocked(ports):
    ports.assignment.get_coder_assignment.side_effect = BusinessRuleError("stale")

    with pytest.raises(BusinessRuleError) as raised:
        use_case(ports).execute({"T"})

    assert raised.value.dispatch_blocked_notice == DispatchBlockedNotice(
        task_id="T",
        dispatch_id="pass",
        status="PRE_PUBLISH_BLOCKED",
        slot_released=True,
    )
    ports.agent_execution.execute.assert_not_called()
    ports.dispatch.block.assert_called_once_with(
        "pass",
        "stage=unknown error=BusinessRuleError",
        pre_publish=True,
        error_code="UNKNOWN_ERROR",
    )
    ports.leadership.release.assert_called_once()


@pytest.mark.parametrize("stage", ["publish", "finalize", "unknown", "invalid"])
def test_publish_or_ambiguous_failure_retains_blocked_slot(ports, stage):
    failure = RuntimeExecutionError("worker failed")
    failure.dispatch_stage = stage
    ports.agent_execution.execute.side_effect = failure

    with pytest.raises(RuntimeExecutionError) as raised:
        use_case(ports).execute({"T"})

    assert raised.value is failure
    expected_stage = stage if stage in ("publish", "finalize") else "unknown"
    assert failure.dispatch_blocked_notice == DispatchBlockedNotice(
        task_id="T",
        dispatch_id="pass",
        status="BLOCKED",
        slot_released=False,
    )
    expected_code = (
        "PUBLISH_TRANSIENT_FAILED" if stage == "publish" else "UNKNOWN_ERROR"
    )
    ports.dispatch.block.assert_called_once_with(
        "pass",
        f"stage={expected_stage} error=RuntimeExecutionError: worker failed",
        error_code=expected_code,
    )
    ports.leadership.release.assert_called_once()


def test_local_test_retry_exhaustion_escalates_releases_slot_and_notifies_owner(ports):
    from agent_workflow.application.notifications import OwnerNotification

    notifier = Mock()
    case = RunDispatchPassUseCase(
        ports.leadership,
        ports.dispatch,
        ports.assignment,
        ports.agent_execution,
        owner_notifier=notifier,
    )
    failure = RuntimeExecutionError("2 tests failed")
    failure.dispatch_stage = "test"
    failure.local_test_retry_exhausted = True
    failure.local_test_failure_summary = "2 tests failed"
    ports.agent_execution.execute.side_effect = failure

    with pytest.raises(RuntimeExecutionError) as raised:
        case.execute({"T"})

    ports.dispatch.escalate_local_test_failure.assert_called_once_with(
        "pass",
        "T",
        "local_test_retry_exhausted: 2 tests failed",
        error_code="LOCAL_TEST_RETRY_EXHAUSTED",
    )
    ports.dispatch.block.assert_not_called()
    ports.leadership.release.assert_called_once()
    assert raised.value.dispatch_blocked_notice.status == "ESCALATED"
    assert raised.value.dispatch_blocked_notice.slot_released is True
    notification = notifier.notify.call_args.args[0]
    assert isinstance(notification, OwnerNotification)
    assert notification.event_type == "ESCALATED"
