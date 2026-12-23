"""Unit tests for AUTO-02: CI failure summary sanitization, repair use case, and reconciliation."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock, Mock

import pytest

from agent_workflow.application.ci.dtos import CiTrackedTaskSnapshot
from agent_workflow.application.ci.failure_summary import (
    MAX_CI_FAILURE_SUMMARY_LENGTH,
    extract_ci_failure_summary,
    sanitize_ci_failure_summary,
)
from agent_workflow.application.ci.use_cases.reconcile_ci import ReconcileCiUseCase
from agent_workflow.application.ci.use_cases.request_ci_repair import (
    RequestCiRepairUseCase,
)
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.domain.ci_evidence import REQUIRED_CI_JOBS, WebhookNotification
from agent_workflow.infrastructure.ci.github_checks import ControllerChecksClient

REPO = "builacviet/agent-workflow"
HEAD = "a" * 40
DELIVERY = "12345678-1234-1234-1234-123456789abc"


def test_sanitize_ci_failure_summary_redacts_secrets_and_bounds_length():
    raw = (
        "pytest failed\n"
        "Authorization: Bearer super_secret_token_123\n"
        "dsn=postgresql://admin:mysecretpass@db.internal:5432/app\n"
        "token=ghp_1234567890abcdef123456\n"
        "key=sk-proj-secret123456\n"
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----\n"
        + ("x" * 600)
    )
    sanitized = sanitize_ci_failure_summary(raw)
    assert len(sanitized) <= MAX_CI_FAILURE_SUMMARY_LENGTH
    assert sanitized.endswith("...")
    assert "super_secret_token_123" not in sanitized
    assert "mysecretpass" not in sanitized
    assert "ghp_1234567890abcdef123456" not in sanitized
    assert "sk-proj-secret123456" not in sanitized
    assert "MIIEowIBAAKCAQEA" not in sanitized
    assert "[REDACTED" in sanitized


def test_extract_ci_failure_summary_includes_failed_steps_and_output():
    runs = [
        {
            "id": 10,
            "name": "Python tests",
            "conclusion": "failure",
            "completed_at": "2026-12-16T10:00:00Z",
            "app": {"slug": "github-actions"},
            "failed_steps": ["Run pytest"],
            "output": {
                "title": "2 tests failed",
                "summary": "AssertionError in test_auth with token=ghp_secretvalue123",
            },
        }
    ]
    summary = extract_ci_failure_summary(runs, check_name="Python tests")
    assert len(summary) <= MAX_CI_FAILURE_SUMMARY_LENGTH
    assert "Python tests" in summary
    assert "Run pytest" in summary
    assert "2 tests failed" in summary
    assert "ghp_secretvalue123" not in summary


def test_request_ci_repair_validates_inputs():
    scope = Mock()
    uc = RequestCiRepairUseCase(scope, clock=lambda: 100.0)

    with pytest.raises(InvalidApplicationRequestError):
        uc.execute(
            task_id=" ",
            pr_number=1,
            head_sha=HEAD,
            repair_heads=0,
            failure_summary="err",
        )
    with pytest.raises(InvalidApplicationRequestError):
        uc.execute(
            task_id="T-1",
            pr_number=0,
            head_sha=HEAD,
            repair_heads=0,
            failure_summary="err",
        )
    with pytest.raises(InvalidApplicationRequestError):
        uc.execute(
            task_id="T-1",
            pr_number=1,
            head_sha="bad",
            repair_heads=0,
            failure_summary="err",
        )
    with pytest.raises(InvalidApplicationRequestError):
        uc.execute(
            task_id="T-1",
            pr_number=1,
            head_sha=HEAD,
            repair_heads=-1,
            failure_summary="err",
        )


def test_request_ci_repair_transitions_when_under_limit_and_commits():
    uow = MagicMock()
    repo = Mock()
    repo.request_repair.return_value = True

    @contextmanager
    def scope():
        yield uow, repo

    uc = RequestCiRepairUseCase(scope, clock=lambda: 1234.5)
    result = uc.execute(
        task_id="AUTO-02",
        pr_number=7,
        head_sha=HEAD,
        repair_heads=1,
        failure_summary="pytest failed with password=secret_pw",
    )
    assert result is True
    repo.request_repair.assert_called_once()
    kwargs = repo.request_repair.call_args.kwargs
    assert kwargs["task_id"] == "AUTO-02"
    assert kwargs["pr_number"] == 7
    assert kwargs["head_sha"] == HEAD
    assert kwargs["repair_round"] == 2
    assert kwargs["now"] == 1234.5
    assert "secret_pw" not in kwargs["failure_summary"]
    assert len(kwargs["failure_summary"]) <= MAX_CI_FAILURE_SUMMARY_LENGTH
    uow.commit.assert_called_once()


def test_request_ci_repair_fails_closed_at_limit_without_opening_scope():
    scope = Mock()
    uc = RequestCiRepairUseCase(scope, clock=lambda: 100.0)

    assert (
        uc.execute(
            task_id="AUTO-02",
            pr_number=7,
            head_sha=HEAD,
            repair_heads=2,
            failure_summary="still failing",
        )
        is False
    )
    scope.assert_not_called()


def _failed_checks_reader():
    checks = Mock()
    checks.installation_id = 17
    checks.get_pull_request.return_value = {
        "number": 21,
        "base": {"repo": {"full_name": REPO}},
        "head": {"sha": HEAD},
    }
    checks.list_check_runs.return_value = {
        "total_count": 1,
        "check_runs": [
            {
                "id": 5,
                "name": "Python tests",
                "head_sha": HEAD,
                "app": {"slug": "github-actions"},
                "status": "completed",
                "conclusion": "failure",
                "completed_at": "2026-12-16T10:00:00Z",
                "event": "push",
                "workflow_path": ".github/workflows/v1-ci.yml",
                "tested_sha": HEAD,
                "workflow_run_id": 44,
                "run_attempt": 1,
                "failed_steps": ["Run pytest"],
                "output": {"title": "Tests failed", "summary": "token=ghp_abc123456"},
            }
        ],
    }
    return checks


@pytest.mark.parametrize("repair_heads", [0, 1])
def test_reconcile_ci_triggers_repair_when_failure_under_limit(repair_heads):
    reader = Mock()
    reader.pending_events.return_value = [
        WebhookNotification(DELIVERY, "workflow_run", "completed", REPO, 17, 44, HEAD)
    ]
    reader.tracked.return_value = (
        CiTrackedTaskSnapshot("task-1", 21, HEAD, "BLOCKED", repair_heads),
    )
    reader.previous_failure.return_value = False
    reader.pr_closure_targets.return_value = ()
    checks = _failed_checks_reader()
    recorder, acknowledger, leadership = Mock(), Mock(), Mock()
    leadership.acquired_scope.side_effect = lambda: contextmanager(lambda: (yield))()
    repair_requester = Mock()
    notifier = Mock()

    uc = ReconcileCiUseCase(
        reader,
        checks,
        recorder=recorder,
        acknowledger=acknowledger,
        leadership=leadership,
        installation_id=17,
        repair_requester=repair_requester,
        notifier=notifier,
    )
    observations = uc.execute()
    assert len(observations) == 1
    assert observations[0].verdict == "FAILURE"
    repair_requester.execute.assert_called_once()
    call_kwargs = repair_requester.execute.call_args.kwargs
    assert call_kwargs["task_id"] == "task-1"
    assert call_kwargs["pr_number"] == 21
    assert call_kwargs["head_sha"] == HEAD
    assert call_kwargs["repair_heads"] == repair_heads
    assert "Run pytest" in call_kwargs["failure_summary"]
    assert "ghp_abc123456" not in call_kwargs["failure_summary"]
    notifier.notify.assert_not_called()
    acknowledger.execute.assert_called_once_with(DELIVERY)


def test_reconcile_ci_blocks_and_notifies_when_repair_limit_reached():
    reader = Mock()
    reader.pending_events.return_value = [
        WebhookNotification(DELIVERY, "workflow_run", "completed", REPO, 17, 44, HEAD)
    ]
    reader.tracked.return_value = (
        CiTrackedTaskSnapshot("task-1", 21, HEAD, "BLOCKED", 2),
    )
    reader.previous_failure.return_value = False
    reader.pr_closure_targets.return_value = ()
    checks = _failed_checks_reader()
    recorder, acknowledger, leadership = Mock(), Mock(), Mock()
    leadership.acquired_scope.side_effect = lambda: contextmanager(lambda: (yield))()
    repair_requester = Mock()
    notifier = Mock()

    uc = ReconcileCiUseCase(
        reader,
        checks,
        recorder=recorder,
        acknowledger=acknowledger,
        leadership=leadership,
        installation_id=17,
        repair_requester=repair_requester,
        notifier=notifier,
    )
    observations = uc.execute()
    assert len(observations) == 1
    assert observations[0].verdict == "FAILURE"
    repair_requester.execute.assert_not_called()
    notifier.notify.assert_called_once()
    notification = notifier.notify.call_args.args[0]
    assert notification.event_type == "BLOCKED"
    assert notification.task_id == "task-1"
    assert notification.reason == "CI_REPAIR_LIMIT_EXCEEDED"


def test_reconcile_ci_triggers_repair_when_compose_smoke_fails_and_other_jobs_pass():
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
    checks.get_pull_request.return_value = {
        "number": 21,
        "base": {"repo": {"full_name": REPO}},
        "head": {"sha": HEAD},
    }
    checks.list_check_runs.return_value = {
        "total_count": len(REQUIRED_CI_JOBS),
        "check_runs": [
            {
                "id": 5 + idx,
                "name": job_name,
                "head_sha": HEAD,
                "app": {"slug": "github-actions"},
                "status": "completed",
                "conclusion": (
                    "failure"
                    if job_name == "PostgreSQL dev Compose smoke"
                    else "success"
                ),
                "completed_at": "2026-12-16T10:00:00Z",
                "event": "push",
                "workflow_path": ".github/workflows/v1-ci.yml",
                "tested_sha": HEAD,
                "workflow_run_id": 44,
                "run_attempt": 1,
                "failed_steps": (
                    ["Test isolated disposable Compose project"]
                    if job_name == "PostgreSQL dev Compose smoke"
                    else []
                ),
            }
            for idx, job_name in enumerate(REQUIRED_CI_JOBS)
        ],
    }
    recorder, acknowledger, leadership = Mock(), Mock(), Mock()
    leadership.acquired_scope.side_effect = lambda: contextmanager(lambda: (yield))()
    repair_requester = Mock()

    uc = ReconcileCiUseCase(
        reader,
        checks,
        recorder=recorder,
        acknowledger=acknowledger,
        leadership=leadership,
        installation_id=17,
        repair_requester=repair_requester,
    )
    observations = uc.execute()
    assert len(observations) == 1
    assert (observations[0].verdict, observations[0].reason) == (
        "FAILURE",
        "REQUIRED_CHECK_FAILED",
    )
    repair_requester.execute.assert_called_once()
    summary = repair_requester.execute.call_args.kwargs["failure_summary"]
    assert "PostgreSQL dev Compose smoke" in summary
    assert "Test isolated disposable Compose project" in summary


def test_controller_checks_client_attaches_failed_steps():
    responses = {
        f"/repos/{REPO}/commits/{HEAD}/check-runs?filter=all&per_page=100&page=1": {
            "total_count": len(REQUIRED_CI_JOBS),
            "check_runs": [
                {
                    "id": 99 + idx,
                    "name": job_name,
                    "head_sha": HEAD,
                    "status": "completed",
                    "conclusion": "failure" if idx == 0 else "success",
                    "completed_at": "2026-12-16T10:00:00Z",
                    "app": {"slug": "github-actions"},
                    "check_suite": {"id": 50},
                }
                for idx, job_name in enumerate(REQUIRED_CI_JOBS)
            ],
        },
        f"/repos/{REPO}/actions/runs?head_sha={HEAD}&per_page=100&page=1": {
            "total_count": 1,
            "workflow_runs": [
                {
                    "id": 77,
                    "check_suite_id": 50,
                    "run_attempt": 1,
                    "head_sha": HEAD,
                    "name": "V1 CI",
                    "path": ".github/workflows/v1-ci.yml",
                    "event": "push",
                    "repository": {"full_name": REPO},
                    "status": "completed",
                    "conclusion": "failure",
                }
            ],
        },
        f"/repos/{REPO}/actions/runs/77/jobs?filter=all&per_page=100&page=1": {
            "total_count": len(REQUIRED_CI_JOBS),
            "jobs": [
                {
                    "id": 99 + idx,
                    "run_id": 77,
                    "run_attempt": 1,
                    "head_sha": HEAD,
                    "name": job_name,
                    "workflow_name": "V1 CI",
                    "status": "completed",
                    "conclusion": "failure" if idx == 0 else "success",
                    "steps": (
                        [
                            {"name": "Checkout", "conclusion": "success"},
                            {"name": "Run pytest", "conclusion": "failure"},
                        ]
                        if idx == 0
                        else [{"name": "Run", "conclusion": "success"}]
                    ),
                }
                for idx, job_name in enumerate(REQUIRED_CI_JOBS)
            ],
        },
    }
    client = ControllerChecksClient(
        installation_id=17,
        token_provider=lambda: "tok",
        request_json=lambda _m, path, _t: responses[path],
    )
    result = client.list_check_runs(REPO, HEAD)
    assert result["total_count"] == len(REQUIRED_CI_JOBS)
    assert result["check_runs"][0]["failed_steps"] == ["Run pytest"]


def test_sanitize_ci_failure_summary_redacts_quoted_keys_and_values():
    raw = (
        'JSON: {"password": "hunter2", "api_key": "space secret \\"quoted\\" end", "ok": "safe_field"} '
        "Python: {'secret': 'my \\'escaped\\' secret with spaces', 'token': 'tok value'} "
        'PlainKey: password="plain key spaced \\"secret\\"" '
        "client_secret='single \\'quoted\\' val' "
        'Unclosed: dsn="unclosed spaced secret'
    )
    sanitized = sanitize_ci_failure_summary(raw, max_length=1000)
    assert '"ok": "safe_field"' in sanitized
    for leaked in (
        "hunter2",
        "space secret",
        "quoted",
        "end",
        "my",
        "escaped",
        "secret with spaces",
        "tok value",
        "plain key",
        "single",
        "val",
        "unclosed spaced",
    ):
        assert leaked not in sanitized

    # Redaction must happen before truncation so no secret prefix survives.
    long_raw = ("a" * 485) + ' {"password": "very_secret_tail_token_123"}'
    truncated = sanitize_ci_failure_summary(long_raw)
    assert len(truncated) <= MAX_CI_FAILURE_SUMMARY_LENGTH
    assert "very_secret" not in truncated
    assert "tail_token" not in truncated
