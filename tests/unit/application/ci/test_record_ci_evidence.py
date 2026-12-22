"""Record trusted CI evidence and sticky failure tests."""

from unittest.mock import MagicMock, Mock

import pytest

from agent_workflow.application.ci.ports import ICiBusinessWriteRepository
from agent_workflow.application.ci.use_cases.record_ci_evidence import (
    RecordCiEvidenceUseCase,
)
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.shared.unit_of_work import IUnitOfWork
from agent_workflow.domain.ci_evidence import CiEvidence, PrClosureTarget
from agent_workflow.domain.ci_tracking import CiRecordSnapshot
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus

HEAD = "a" * 40
OTHER = "b" * 40
REPOSITORY = "builacviet/agent-workflow"
DELIVERY = "12345678-1234-1234-1234-123456789abc"


def scope_with(operation):
    uow = MagicMock(spec=IUnitOfWork)
    scope = MagicMock()
    scope.__enter__.return_value = (uow, operation)
    return Mock(return_value=scope), uow, scope


def evidence(verdict="SUCCESS"):
    return CiEvidence(
        "task-1",
        REPOSITORY,
        17,
        21,
        HEAD,
        HEAD,
        HEAD,
        "Python tests",
        "github-actions",
        verdict,
        {
            "SUCCESS": "REQUIRED_CHECK_PASSED",
            "FAILURE": "REQUIRED_CHECK_FAILED",
            "BLOCKED": "CHECK_PENDING",
        }[verdict],
        91,
        92,
        1,
        "2026-11-10T00:00:00Z",
        "2026-11-10T00:01:00Z",
    )


@pytest.mark.parametrize(
    ("had_failure", "incoming", "expected"),
    [
        (False, "SUCCESS", "SUCCESS"),
        (False, "BLOCKED", "BLOCKED"),
        (False, "FAILURE", "FAILURE"),
        (True, "SUCCESS", "FAILURE"),
        (True, "BLOCKED", "FAILURE"),
    ],
)
def test_record_verdict_is_domain_owned(had_failure, incoming, expected):
    operation = Mock(spec=ICiBusinessWriteRepository)
    operation.load_for_record.return_value = CiRecordSnapshot(
        REPOSITORY, HEAD, 21, HEAD, had_failure
    )
    provider, uow, scope = scope_with(operation)
    ev = evidence(incoming)
    RecordCiEvidenceUseCase(provider).execute(ev)
    operation.load_for_record.assert_called_once_with("task-1")
    operation.record.assert_called_once_with(ev, expected)
    provider.assert_called_once_with()
    uow.commit.assert_called_once_with()
    uow.__exit__.assert_called_once()
    scope.__exit__.assert_called_once()


def test_record_rejects_stale_head_before_inserting():
    operation = Mock(spec=ICiBusinessWriteRepository)
    operation.load_for_record.return_value = CiRecordSnapshot(
        REPOSITORY, OTHER, 21, HEAD, False
    )
    provider, uow, _ = scope_with(operation)
    with pytest.raises(BusinessRuleError, match="mismatched"):
        RecordCiEvidenceUseCase(provider).execute(evidence())
    operation.record.assert_not_called()
    uow.commit.assert_not_called()


def test_record_pr_closure_validates_merge_commit_sha_and_commits():
    operation = Mock(spec=ICiBusinessWriteRepository)
    operation.record_pr_closure.return_value = True
    provider, uow, _ = scope_with(operation)
    target = PrClosureTarget("task-1", 21, HEAD, "codex/task-1")
    use_case = RecordCiEvidenceUseCase(provider)

    assert use_case.record_pr_closure(
        target, WorkflowStatus.MERGED, merge_commit_sha=OTHER
    )
    operation.record_pr_closure.assert_called_once_with(
        target, WorkflowStatus.MERGED, merge_commit_sha=OTHER
    )
    uow.commit.assert_called_once_with()

    operation.reset_mock()
    uow.reset_mock()
    assert use_case.record_pr_closure(target, WorkflowStatus.CANCELLED)
    operation.record_pr_closure.assert_called_once_with(
        target, WorkflowStatus.CANCELLED, merge_commit_sha=None
    )
    uow.commit.assert_called_once_with()


@pytest.mark.parametrize(
    ("status", "merge_commit_sha"),
    [
        (WorkflowStatus.MERGED, None),
        (WorkflowStatus.MERGED, ""),
        (WorkflowStatus.MERGED, "short"),
        (WorkflowStatus.MERGED, "A" * 40),
        (WorkflowStatus.CANCELLED, OTHER),
    ],
)
def test_record_pr_closure_rejects_invalid_merge_commit_sha(status, merge_commit_sha):
    operation = Mock(spec=ICiBusinessWriteRepository)
    provider, uow, _ = scope_with(operation)
    target = PrClosureTarget("task-1", 21, HEAD, "codex/task-1")

    with pytest.raises(InvalidApplicationRequestError):
        RecordCiEvidenceUseCase(provider).record_pr_closure(
            target, status, merge_commit_sha=merge_commit_sha
        )

    provider.assert_not_called()
    operation.record_pr_closure.assert_not_called()
    uow.commit.assert_not_called()


def test_ready_queue_preflight_does_not_commit():
    repository = Mock(spec=ICiBusinessWriteRepository)
    repository.has_ready_queued_task.return_value = False
    provider, uow, _ = scope_with(repository)
    assert not RecordCiEvidenceUseCase(provider).has_ready_queued_task()
    uow.commit.assert_not_called()


@pytest.mark.parametrize("task_id", [None, "task-1"])
def test_ready_queue_commits_only_a_successful_promotion(task_id):
    repository = Mock(spec=ICiBusinessWriteRepository)
    repository.promote_ready_queued_task.return_value = task_id
    provider, uow, _ = scope_with(repository)
    assert RecordCiEvidenceUseCase(provider).promote_ready_queued_task(HEAD) == task_id
    repository.promote_ready_queued_task.assert_called_once_with(HEAD)
    assert uow.commit.call_count == (1 if task_id else 0)


@pytest.mark.parametrize("sha", [None, "", " " * 40, "a" * 39, "A" * 40])
def test_ready_queue_invalid_sha_rejects_before_opening_uow(sha):
    provider = Mock()
    with pytest.raises(BusinessRuleError):
        RecordCiEvidenceUseCase(provider).promote_ready_queued_task(sha)
    provider.assert_not_called()
