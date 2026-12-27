"""Integration tests for AUTO-02: SqlAlchemyCiRepairRepository & Controller CI auto-repair."""

from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from agent_workflow.application.ci.dtos import CiTrackedTaskSnapshot
from agent_workflow.application.ci.use_cases.reconcile_ci import ReconcileCiUseCase
from agent_workflow.application.ci.use_cases.request_ci_repair import (
    RequestCiRepairUseCase,
)
from agent_workflow.composition.ci_deps import create_ci_reconcile_use_case
from agent_workflow.domain.ci_evidence import REQUIRED_CI_JOBS, WebhookNotification
from agent_workflow.domain.states import CiVerdict, WorkflowStatus
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.infrastructure.ci.repair_repository import (
    SqlAlchemyCiRepairRepository,
)
from agent_workflow.infrastructure.database.models import CITask, Task, TaskEvent
from agent_workflow.interfaces.cli import ci_controller

HEAD_1 = "a" * 40
HEAD_2 = "b" * 40
HEAD_3 = "c" * 40
DELIVERY = "12345678-1234-1234-1234-123456789abc"


def _make_sqlite_session() -> Session:
    engine = create_engine("sqlite:///:memory:")
    Task.__table__.create(engine)
    CITask.__table__.create(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE task_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    previous_status TEXT,
                    next_status TEXT NOT NULL,
                    action TEXT NOT NULL,
                    sha TEXT,
                    timestamp REAL NOT NULL,
                    metadata TEXT NOT NULL
                )
                """
            )
        )
    return Session(engine)


def _make_task(head_sha: str) -> Task:
    return Task(
        task_id="AUTO-02",
        metadata_text="{}",
        repository=REPOSITORY,
        branch="codex/auto-02",
        base_sha="0" * 40,
        current_head_sha=head_sha,
        requested_effort="medium",
        require_verified_effort=0,
        max_review_rounds=2,
        completed_review_rounds=0,
        status=WorkflowStatus.READY_IN_REVIEW,
        priority=1,
        created_at=100.0,
        updated_at=100.0,
    )


def test_sqlalchemy_ci_repair_repository_transitions_and_records_event():
    session = _make_sqlite_session()
    with session.begin():
        session.add(_make_task(HEAD_1))
        session.flush()
        session.add(
            CITask(
                task_id="AUTO-02",
                pr_number=42,
                head_sha=HEAD_1,
                verdict=CiVerdict.FAILURE,
                repair_heads=0,
            )
        )

    repo = SqlAlchemyCiRepairRepository(session)
    with session.begin():
        transitioned = repo.request_repair(
            task_id="AUTO-02",
            pr_number=42,
            head_sha=HEAD_1,
            repair_round=1,
            failure_summary="CI check 'Python tests' failed: Run pytest",
            now=200.0,
        )
        assert transitioned is True

    task = session.get(Task, "AUTO-02")
    binding = session.get(CITask, "AUTO-02")
    assert task is not None
    assert binding is not None
    assert task.status == WorkflowStatus.CHANGES_REQUESTED
    assert task.updated_at == 200.0
    assert binding.repair_heads == 1
    events = session.query(TaskEvent).filter_by(task_id="AUTO-02").all()
    assert len(events) == 1
    assert events[0].action == "CI_FAILURE_REPAIR_REQUESTED"
    assert events[0].previous_status == WorkflowStatus.READY_IN_REVIEW
    assert events[0].next_status == WorkflowStatus.CHANGES_REQUESTED
    meta = json.loads(events[0].metadata_text)
    assert meta == {
        "failure_summary": "CI check 'Python tests' failed: Run pytest",
        "head_sha": HEAD_1,
        "pr_number": 42,
        "repair_round": 1,
    }


def test_sqlalchemy_ci_repair_repository_fails_closed_at_repair_limit():
    session = _make_sqlite_session()
    with session.begin():
        session.add(_make_task(HEAD_3))
        session.flush()
        session.add(
            CITask(
                task_id="AUTO-02",
                pr_number=42,
                head_sha=HEAD_3,
                verdict=CiVerdict.FAILURE,
                repair_heads=2,
            )
        )

    repo = SqlAlchemyCiRepairRepository(session)
    with session.begin():
        transitioned = repo.request_repair(
            task_id="AUTO-02",
            pr_number=42,
            head_sha=HEAD_3,
            repair_round=3,
            failure_summary="still failing",
            now=300.0,
        )
        assert transitioned is False

    task = session.get(Task, "AUTO-02")
    assert task is not None
    assert task.status == WorkflowStatus.READY_IN_REVIEW
    assert session.query(TaskEvent).filter_by(task_id="AUTO-02").count() == 0


def test_sqlalchemy_ci_repair_repository_increments_repair_heads_and_blocks_third():
    session = _make_sqlite_session()
    with session.begin():
        session.add(_make_task(HEAD_1))
        session.flush()
        session.add(
            CITask(
                task_id="AUTO-02",
                pr_number=42,
                head_sha=HEAD_1,
                verdict=CiVerdict.FAILURE,
                repair_heads=0,
            )
        )

    repo = SqlAlchemyCiRepairRepository(session)
    with session.begin():
        assert (
            repo.request_repair(
                task_id="AUTO-02",
                pr_number=42,
                head_sha=HEAD_1,
                repair_round=1,
                failure_summary="1st CI failure",
                now=200.0,
            )
            is True
        )
    with session.begin():
        task = session.get(Task, "AUTO-02")
        binding = session.get(CITask, "AUTO-02")
        assert task is not None and binding is not None
        assert binding.repair_heads == 1
        assert task.status == WorkflowStatus.CHANGES_REQUESTED
        task.status = WorkflowStatus.READY_IN_REVIEW
        task.current_head_sha = HEAD_2
        binding.head_sha = HEAD_2
        binding.verdict = CiVerdict.FAILURE

    with session.begin():
        assert (
            repo.request_repair(
                task_id="AUTO-02",
                pr_number=42,
                head_sha=HEAD_2,
                repair_round=2,
                failure_summary="2nd CI failure",
                now=300.0,
            )
            is True
        )
    with session.begin():
        task = session.get(Task, "AUTO-02")
        binding = session.get(CITask, "AUTO-02")
        assert task is not None and binding is not None
        assert binding.repair_heads == 2
        assert task.status == WorkflowStatus.CHANGES_REQUESTED
        task.status = WorkflowStatus.READY_IN_REVIEW
        task.current_head_sha = HEAD_3
        binding.head_sha = HEAD_3
        binding.verdict = CiVerdict.FAILURE

    with session.begin():
        assert (
            repo.request_repair(
                task_id="AUTO-02",
                pr_number=42,
                head_sha=HEAD_3,
                repair_round=3,
                failure_summary="3rd CI failure",
                now=400.0,
            )
            is False
        )
    with session.begin():
        task = session.get(Task, "AUTO-02")
        binding = session.get(CITask, "AUTO-02")
        assert task is not None and binding is not None
        assert binding.repair_heads == 2
        assert task.status == WorkflowStatus.READY_IN_REVIEW
        assert session.query(TaskEvent).filter_by(task_id="AUTO-02").count() == 2


def test_ci_failure_auto_repair_then_pass_and_limit_through_ci_controller():
    """End-to-end Controller pass: FAILURE -> CHANGES_REQUESTED, then SUCCESS, and BLOCKED at limit."""
    session = _make_sqlite_session()
    with session.begin():
        session.add(_make_task(HEAD_1))
        session.flush()
        session.add(
            CITask(
                task_id="AUTO-02",
                pr_number=42,
                head_sha=HEAD_1,
                verdict=CiVerdict.BLOCKED,
                repair_heads=0,
            )
        )

    @contextmanager
    def repair_scope():
        uow = MagicMock()
        repo = SqlAlchemyCiRepairRepository(session)
        with session.begin():
            yield uow, repo

    def make_checks(head_sha: str, conclusion: str):
        checks = Mock(installation_id=17)
        checks.get_pull_request.return_value = {
            "number": 42,
            "base": {"repo": {"full_name": REPO_NAME}},
            "head": {"sha": head_sha},
        }
        checks.list_check_runs.return_value = {
            "total_count": len(REQUIRED_CI_JOBS),
            "check_runs": [
                {
                    "id": 10 + idx,
                    "name": job_name,
                    "head_sha": head_sha,
                    "app": {"slug": "github-actions"},
                    "status": "completed",
                    "conclusion": conclusion if idx == 0 else "success",
                    "completed_at": "2026-12-16T10:00:00Z",
                    "event": "push",
                    "workflow_path": ".github/workflows/v1-ci.yml",
                    "tested_sha": head_sha,
                    "workflow_run_id": 44,
                    "run_attempt": 1,
                    "failed_steps": (
                        ["Run pytest"] if idx == 0 and conclusion == "failure" else []
                    ),
                }
                for idx, job_name in enumerate(REQUIRED_CI_JOBS)
            ],
        }
        return checks

    REPO_NAME = REPOSITORY
    reader = Mock()
    reader.pending_events.return_value = [
        WebhookNotification(
            DELIVERY, "workflow_run", "completed", REPOSITORY, 17, 44, HEAD_1
        )
    ]
    reader.tracked.return_value = (
        CiTrackedTaskSnapshot("AUTO-02", 42, HEAD_1, "BLOCKED", 0),
    )
    reader.previous_failure.return_value = False
    reader.pr_closure_targets.return_value = ()

    def record_evidence(ev):
        with session.begin():
            binding = session.get(CITask, ev.task_id)
            assert binding is not None
            binding.verdict = ev.verdict

    recorder = SimpleNamespace(
        execute=record_evidence,
        has_ready_queued_task=lambda: False,
    )
    acknowledger = Mock()
    leadership = Mock()
    leadership.acquired_scope.side_effect = lambda: contextmanager(lambda: (yield))()
    notifier = Mock()

    # 1) First CI FAILURE -> task transitions to CHANGES_REQUESTED
    uc_fail = ReconcileCiUseCase(
        reader,
        make_checks(HEAD_1, "failure"),
        recorder=recorder,
        acknowledger=acknowledger,
        leadership=leadership,
        installation_id=17,
        repair_requester=RequestCiRepairUseCase(repair_scope, clock=lambda: 200.0),
        notifier=notifier,
    )
    resp = ci_controller.run_ci_pass(uc_fail, ci_controller.CiRunRequest(startup=False))
    assert resp == ci_controller.CiRunResponse(observed_count=1, blocked_count=0)

    # 2) Simulate repair handoff -> new HEAD_2, READY_IN_REVIEW, CI PASS
    # Note: repair_heads was already incremented to 1 by SqlAlchemyCiRepairRepository.
    with session.begin():
        task = session.get(Task, "AUTO-02")
        assert task is not None
        assert task.status == WorkflowStatus.CHANGES_REQUESTED
        binding = session.get(CITask, "AUTO-02")
        assert binding is not None
        assert binding.repair_heads == 1
        task.status = WorkflowStatus.READY_IN_REVIEW
        task.current_head_sha = HEAD_2
        binding.head_sha = HEAD_2
        binding.verdict = CiVerdict.BLOCKED

    reader.tracked.return_value = (
        CiTrackedTaskSnapshot("AUTO-02", 42, HEAD_2, "BLOCKED", 1),
    )
    uc_pass = ReconcileCiUseCase(
        reader,
        make_checks(HEAD_2, "success"),
        recorder=recorder,
        acknowledger=acknowledger,
        leadership=leadership,
        installation_id=17,
        repair_requester=RequestCiRepairUseCase(repair_scope, clock=lambda: 300.0),
        notifier=notifier,
    )
    resp_pass = ci_controller.run_ci_pass(
        uc_pass, ci_controller.CiRunRequest(startup=False)
    )
    assert resp_pass == ci_controller.CiRunResponse(observed_count=1, blocked_count=0)
    notifier.notify.assert_not_called()

    # 3) Exceeding 2 repair rounds (repair_heads == 2) -> fail-closed & notify BLOCKED
    with session.begin():
        task = session.get(Task, "AUTO-02")
        binding = session.get(CITask, "AUTO-02")
        assert task is not None and binding is not None
        assert binding.verdict == CiVerdict.SUCCESS
        assert task.status == WorkflowStatus.READY_IN_REVIEW
        task.current_head_sha = HEAD_3
        binding.head_sha = HEAD_3
        binding.verdict = CiVerdict.BLOCKED
        binding.repair_heads = 2

    reader.tracked.return_value = (
        CiTrackedTaskSnapshot("AUTO-02", 42, HEAD_3, "BLOCKED", 2),
    )
    uc_limit = ReconcileCiUseCase(
        reader,
        make_checks(HEAD_3, "failure"),
        recorder=recorder,
        acknowledger=acknowledger,
        leadership=leadership,
        installation_id=17,
        repair_requester=RequestCiRepairUseCase(repair_scope, clock=lambda: 400.0),
        notifier=notifier,
    )
    ci_controller.run_ci_pass(uc_limit, ci_controller.CiRunRequest(startup=False))
    with session.begin():
        task = session.get(Task, "AUTO-02")
        assert task is not None
        assert task.status == WorkflowStatus.READY_IN_REVIEW
    notifier.notify.assert_called_once()
    assert notifier.notify.call_args.args[0].event_type == "BLOCKED"


def test_create_ci_reconcile_use_case_wires_repair_requester():
    factory = Mock()
    checks = Mock(installation_id=17)
    uc = create_ci_reconcile_use_case(factory, checks, installation_id=17)
    assert isinstance(uc.repair_requester, RequestCiRepairUseCase)


def test_ci_repair_event_metadata_redacts_json_and_python_quoted_secrets():
    session = _make_sqlite_session()
    with session.begin():
        session.add(_make_task(HEAD_1))
        session.flush()
        session.add(
            CITask(
                task_id="AUTO-02",
                pr_number=42,
                head_sha=HEAD_1,
                verdict=CiVerdict.FAILURE,
                repair_heads=0,
            )
        )

    @contextmanager
    def repair_scope():
        uow = MagicMock()
        repo = SqlAlchemyCiRepairRepository(session)
        with session.begin():
            yield uow, repo

    uc = RequestCiRepairUseCase(repair_scope, clock=lambda: 250.0)
    transitioned = uc.execute(
        task_id="AUTO-02",
        pr_number=42,
        head_sha=HEAD_1,
        repair_heads=0,
        failure_summary=(
            'CI failed with {"password": "hunter2 spaced \\"quote\\""} '
            "and {'api_key': 'py secret \\'val\\' with spaces'}"
        ),
    )
    assert transitioned is True

    events = session.query(TaskEvent).filter_by(task_id="AUTO-02").all()
    assert len(events) == 1
    meta = json.loads(events[0].metadata_text)
    summary = meta["failure_summary"]
    assert "[REDACTED]" in summary
    for leaked in ("hunter2", "spaced", "quote", "py secret", "val", "with spaces"):
        assert leaked not in summary
        assert leaked not in events[0].metadata_text
