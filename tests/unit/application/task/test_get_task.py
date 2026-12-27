"""Unit tests for GetTaskUseCase and MCP get_task response mapping."""

from __future__ import annotations

import pytest

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.task.backlog_dtos import TaskDetails
from agent_workflow.application.task.use_cases.get_task import GetTaskUseCase
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.backlog import PhaseAssignment
from agent_workflow.interfaces.mcp.tools import _task_details_response


class _FakeReader:
    def __init__(self, tasks: dict[str, TaskDetails]) -> None:
        self._tasks = tasks

    def list_tasks(self, *, status=None, parent_task_id=None):
        return ()

    def get_task(self, task_id: str) -> TaskDetails | None:
        return self._tasks.get(task_id)


def _sample_details(
    *,
    task_id: str = "SH-MCP-1",
    status: WorkflowStatus = WorkflowStatus.DRAFT,
    current_head_sha: str | None = None,
    phase_assignments: dict[str, PhaseAssignment] | None = None,
) -> TaskDetails:
    return TaskDetails(
        task_id=task_id,
        status=status,
        current_head_sha=current_head_sha,
        priority=68,
        parent_task_id="SH-PARENT",
        max_review_rounds=2,
        completed_review_rounds=0,
        created_at=100.0,
        updated_at=200.0,
        title="Sample task",
        description="Task description",
        acceptance_criteria=("AC-1", "AC-2"),
        definition_of_done="Done",
        repository="builacviet/agent-workflow",
        branch="codex/sh-mcp-1",
        base_sha=None,
        requested_effort="medium",
        risk_level="low",
        require_verified_effort=False,
        context_paths=("src/a.py",),
        allowed_write_paths=("src/b.py",),
        synthetic=False,
        depends_on=("SH-DEP-1",),
        dependencies_met=True,
        phase_assignments=phase_assignments or {},
    )


def test_get_task_returns_full_draft_details_and_maps_response() -> None:
    details = _sample_details(
        current_head_sha="a" * 40,
        phase_assignments={
            "dev.code": PhaseAssignment(
                agent="codex-dev",
                provider="openai",
                model="gpt-6-luna",
                effort="high",
            )
        },
    )
    use_case = GetTaskUseCase(_FakeReader({"SH-MCP-1": details}))
    result = use_case.execute("SH-MCP-1")
    payload = _task_details_response(result)

    assert payload["task_id"] == "SH-MCP-1"
    assert payload["status"] == "DRAFT"
    assert payload["current_head_sha"] == "a" * 40
    assert payload["priority"] == 68
    assert payload["parent_task_id"] == "SH-PARENT"
    assert payload["max_review_rounds"] == 2
    assert payload["completed_review_rounds"] == 0
    assert payload["created_at"] == 100.0
    assert payload["updated_at"] == 200.0
    assert payload["title"] == "Sample task"
    assert payload["description"] == "Task description"
    assert payload["acceptance_criteria"] == ["AC-1", "AC-2"]
    assert payload["definition_of_done"] == "Done"
    assert payload["context_paths"] == ["src/a.py"]
    assert payload["allowed_write_paths"] == ["src/b.py"]
    assert payload["synthetic"] is False
    assert payload["depends_on"] == ["SH-DEP-1"]
    assert payload["dependencies_met"] is True
    assert payload["phase_assignments"]["dev.code"]["model"] == "gpt-6-luna"


def test_get_task_rejects_blank_or_unknown_task_id() -> None:
    use_case = GetTaskUseCase(_FakeReader({}))
    with pytest.raises(InvalidApplicationRequestError):
        use_case.execute("   ")
    with pytest.raises(InvalidApplicationRequestError, match="not found"):
        use_case.execute("MISSING-1")
