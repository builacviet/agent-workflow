from __future__ import annotations

import pytest

from agent_workflow.application.task.backlog_dtos import (
    ResumeTaskInput,
    TaskBacklogRecord,
)
from agent_workflow.application.task.use_cases.resume_task import ResumeTaskUseCase
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus


class _Uow:
    committed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, _exc, _tb):
        return None

    def commit(self):
        self.committed = True


class _Repository:
    def __init__(
        self,
        status=WorkflowStatus.BLOCKED,
        current_head_sha="b" * 40,
        latest_error_code: str | None = None,
    ):
        self.latest_error_code = latest_error_code
        self.record = TaskBacklogRecord(
            task_id="T-1",
            title="Task",
            description="Description",
            acceptance_criteria=(),
            definition_of_done="Done",
            repository="builacviet/agent-workflow",
            branch="feature/t-1",
            base_sha="a" * 40,
            requested_effort="medium",
            risk_level="low",
            require_verified_effort=False,
            context_paths=(),
            allowed_write_paths=("src",),
            parent_task_id=None,
            depends_on=(),
            priority=1,
            status=status,
            created_at=1.0,
            updated_at=2.0,
            current_head_sha=current_head_sha,
        )
        self.saved = None

    def get_for_update(self, _task_id):
        return self.record

    def lock_open_dispatch_statuses(self, _task_id):
        return ("BLOCKED",)

    def latest_dispatch_error_code(self, _task_id):
        return self.latest_error_code

    def get_task_statuses(self, _task_ids):
        return {}

    def resume_task(self, **kwargs):
        self.saved = kwargs


def test_resume_code_preserves_and_extends_scope_and_records_audit():
    uow = _Uow()
    repo = _Repository()
    result = ResumeTaskUseCase(uow, repo, clock=lambda: 42.0).execute(
        ResumeTaskInput("T-1", "resume_code", "fix the failing edge", ("tests/unit",))
    )
    assert uow.committed
    assert result.status is WorkflowStatus.DRAFT
    assert result.allowed_write_paths == ("src", "tests/unit")
    assert (
        "Resume instruction: fix the failing edge" in repo.saved["record"].description
    )
    assert repo.saved["added_allowed_write_paths"] == ("tests/unit",)


def test_resume_code_without_prior_head_requires_reopening_task():
    uow = _Uow()
    repo = _Repository(current_head_sha=None)

    with pytest.raises(BusinessRuleError, match="reopen_blocked_task"):
        ResumeTaskUseCase(uow, repo).execute(
            ResumeTaskInput("T-1", "resume_code", "fix the failure")
        )

    assert not uow.committed
    assert repo.saved is None


def test_resume_code_with_prior_head_succeeds():
    uow = _Uow()
    repo = _Repository(current_head_sha="b" * 40)

    result = ResumeTaskUseCase(uow, repo).execute(
        ResumeTaskInput("T-1", "resume_code", "fix the failure")
    )

    assert uow.committed
    assert result.status is WorkflowStatus.DRAFT
    assert repo.saved["resume_mode"] == "resume_code"


def test_resume_audit_paths_contains_only_new_scope_entries():
    repo = _Repository()
    repo.record = TaskBacklogRecord(
        **{**repo.record.__dict__, "allowed_write_paths": ("src", "tests/unit")}
    )
    ResumeTaskUseCase(_Uow(), repo).execute(
        ResumeTaskInput("T-1", "resume_code", "fix", ("tests/unit", "docs/new"))
    )
    assert repo.saved["added_allowed_write_paths"] == ("docs/new",)


def test_retry_publish_requests_publish_only_dispatch_without_changing_description():
    repo = _Repository()
    result = ResumeTaskUseCase(_Uow(), repo).execute(
        ResumeTaskInput("T-1", "retry_publish", "retry the failed publication")
    )

    assert result.status is WorkflowStatus.READY
    assert repo.saved["resume_mode"] == "retry_publish"
    assert repo.saved["record"].description == "Description"
    assert repo.saved["added_allowed_write_paths"] == ()


def test_retry_publish_is_allowed_before_first_published_head():
    repo = _Repository(current_head_sha=None)

    result = ResumeTaskUseCase(_Uow(), repo).execute(
        ResumeTaskInput("T-1", "retry_publish", "retry initial publication")
    )

    assert result.status is WorkflowStatus.READY
    assert repo.saved["resume_mode"] == "retry_publish"


def test_resume_rejects_protected_scope_without_owner_confirmation():
    uow = _Uow()
    repo = _Repository()
    with pytest.raises(BusinessRuleError, match="Owner confirmation"):
        ResumeTaskUseCase(uow, repo).execute(
            ResumeTaskInput("T-1", "resume_code", "fix", ("AGENTS.md",))
        )
    assert not uow.committed
    assert repo.saved is None


def test_extra_review_round_keeps_two_round_cap_and_rewinds_counter():
    repo = _Repository(WorkflowStatus.ESCALATED)
    result = ResumeTaskUseCase(_Uow(), repo).execute(
        ResumeTaskInput(
            "T-1",
            "extra_review_round",
            "Owner approved one more review",
            owner_confirmed_extra_review=True,
        )
    )
    assert result.status is WorkflowStatus.CHANGES_REQUESTED
    assert repo.saved["completed_review_rounds"] == 1


@pytest.mark.parametrize("mode", ("resume_code", "retry_publish"))
def test_resume_rejects_handoff_only_output(mode: str):
    uow = _Uow()
    repo = _Repository(
        status=WorkflowStatus.ESCALATED,
        current_head_sha="b" * 40,
        latest_error_code="HANDOFF_ONLY_OUTPUT",
    )
    with pytest.raises(BusinessRuleError, match="HANDOFF_ONLY_OUTPUT"):
        ResumeTaskUseCase(uow, repo).execute(
            ResumeTaskInput("T-1", mode, "try resuming")
        )
    assert not uow.committed
    assert repo.saved is None
