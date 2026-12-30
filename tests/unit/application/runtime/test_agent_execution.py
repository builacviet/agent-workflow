"""Direct input and CI policy tests for the Application execution service."""

from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import Mock

import pytest

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.dtos import RuntimePlan, RuntimeSpec
from agent_workflow.application.runtime.ports import (
    ICiTracking,
    IDispatchEvidence,
    IRuntimeEngine,
    IRuntimeRegistry,
    IRuntimeWorkspace,
    RuntimeAdapters,
)
from agent_workflow.application.runtime.services.agent_execution import (
    AgentExecutionResult,
    AgentExecutionService,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.workflow_identity import REPOSITORY

CLAIM = DispatchClaim(
    "a" * 32,
    "TASK",
    "b" * 40,
    9_999_999_999.0,
    0,
    identity=DispatchIdentity(1, 2, "fixture-app", 123),
)
CONTEXT = {"task_id": "TASK"}
TASK = ReviewTask(
    task_id=CLAIM.task_id,
    repository=REPOSITORY,
    branch="codex/test",
    base_sha=CLAIM.input_sha,
    current_head_sha=None,
    requested_effort="medium",
    require_verified_effort=0,
    max_review_rounds=2,
    completed_review_rounds=CLAIM.round_number,
    status=WorkflowStatus.READY,
    created_at=0,
    updated_at=0,
    context_paths=(),
    spec_json="{}",
)
DETAILS = CoderAssignmentOutput(
    GetReviewContextOutput(TASK, 1, 2, None, None, (), ()), ()
)
ASSIGNMENT = CONTEXT | {
    "status": TASK.status,
    "completed_review_rounds": TASK.completed_review_rounds,
    "base_sha": TASK.base_sha,
    "current_head_sha": TASK.current_head_sha,
    "details": DETAILS,
}


@pytest.fixture
def dependencies():
    engine = Mock(spec=IRuntimeEngine)
    engine.bind_engine.return_value = nullcontext()
    workspace = Mock(spec=IRuntimeWorkspace)
    registry = Mock(spec=IRuntimeRegistry)
    registry.plan.return_value = RuntimePlan(("agent",))
    registry.approved_image_id.return_value = None
    return {
        "adapter_factory": Mock(return_value=RuntimeAdapters(engine, workspace)),
        "runtime_spec": Mock(return_value=RuntimeSpec("fake", "fixture", "model")),
        "registry": registry,
        "assignment_payload": Mock(return_value=CONTEXT),
        "dispatch": Mock(spec=IDispatchEvidence),
        "handoff_provider": Mock(),
        "ci": Mock(spec=ICiTracking),
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"claim": None},
        {"assignment": None},
        {"claim": {}},
        {"claim": replace(CLAIM, task_id=None)},
        {"claim": replace(CLAIM, task_id=""), "assignment": {"task_id": ""}},
        {"claim": replace(CLAIM, task_id=" TASK"), "assignment": {"task_id": " TASK"}},
        {"assignment": ASSIGNMENT | {"task_id": "OTHER"}},
        {"assignment": CONTEXT},
        {
            "assignment": ASSIGNMENT
            | {
                "details": replace(
                    DETAILS,
                    context=replace(
                        DETAILS.context, task=replace(TASK, task_id="OTHER")
                    ),
                )
            }
        },
        {"assignment": ASSIGNMENT | {"details": replace(DETAILS, context=None)}},
        {
            "assignment": ASSIGNMENT
            | {"details": replace(DETAILS, context=replace(DETAILS.context, task=None))}
        },
    ],
)
def test_invalid_execution_input_precedes_port_effects(dependencies, changes):
    guard = Mock()
    service = AgentExecutionService(**dependencies, require_ci_tracking=True)
    args = {"claim": CLAIM, "assignment": ASSIGNMENT, "guard": guard}
    with pytest.raises(InvalidApplicationRequestError, match="invalid agent execution"):
        service.execute(**(args | changes))
    assert all(not port.mock_calls for port in dependencies.values())
    guard.assert_not_called()


def test_retry_publish_runs_publish_stage_without_coder_or_test(dependencies):
    import json
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace

    claim = replace(CLAIM, resume_mode="retry_publish")
    workspace = dependencies["adapter_factory"].return_value.workspace
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        old_stage = root / ("c" * 32)
        source = old_stage / "source"
        source.mkdir(parents=True)
        (source / "changed.py").write_text("passed tests", encoding="utf-8")
        digest = "d" * 64
        (old_stage / ".host-test-pass.json").write_text(
            json.dumps(
                {
                    "task_id": claim.task_id,
                    "input_sha": claim.input_sha,
                    "tested_digest": digest,
                    "test_summary": "scoped pytest: exit 0",
                }
            ),
            encoding="utf-8",
        )
        workspace.prepare_stage.return_value = (
            root / claim.dispatch_id,
            {
                "input_sha": claim.input_sha,
                "context": {"current_head_sha": None},
            },
        )
        workspace.source.side_effect = lambda stage: stage / "source"
        workspace.source_digest.return_value = digest
        dependencies["assignment_payload"].return_value = CONTEXT | {
            "current_head_sha": None
        }
        workspace.validated_result.return_value = SimpleNamespace(head_sha="c" * 40)
        service = AgentExecutionService(**dependencies, require_ci_tracking=False)

        result = service.execute(claim, ASSIGNMENT, Mock())

        assert result.head_sha == "c" * 40
        calls = dependencies[
            "adapter_factory"
        ].return_value.engine.run_stage.call_args_list
        assert [call.args[2] for call in calls] == ["publish"]
        assert calls[0].args[1] == old_stage
        assert json.loads(calls[0].args[3])["context"]["current_head_sha"] is None
        assert json.loads(calls[0].args[3])["input_sha"] == claim.input_sha
        assert json.loads(calls[0].args[3])["test_summary"] == "scoped pytest: exit 0"
        dependencies["adapter_factory"].return_value.engine.run_code.assert_not_called()
        dependencies["registry"].result.assert_not_called()
        dependencies["dispatch"].record_publish_retry_evidence.assert_not_called()


def test_pre_push_retry_publish_fails_closed_without_preserved_tested_source(
    dependencies,
):
    from pathlib import Path

    claim = replace(CLAIM, resume_mode="retry_publish")
    workspace = dependencies["adapter_factory"].return_value.workspace
    workspace.prepare_stage.return_value = (
        Path("/tmp/work/dispatch/") / claim.dispatch_id,
        {},
    )
    service = AgentExecutionService(**dependencies, require_ci_tracking=False)

    with pytest.raises(
        RuntimeContractError, match="preserved source with verified test-pass"
    ):
        service.execute(claim, ASSIGNMENT, Mock())

    dependencies["adapter_factory"].return_value.engine.run_stage.assert_not_called()
    dependencies["adapter_factory"].return_value.engine.run_code.assert_not_called()


def test_post_push_retry_publish_keeps_existing_stage_behavior(dependencies):
    import json
    from pathlib import Path
    from types import SimpleNamespace

    task = replace(TASK, current_head_sha="c" * 40)
    details = replace(DETAILS, context=replace(DETAILS.context, task=task))
    assignment = ASSIGNMENT | {
        "current_head_sha": task.current_head_sha,
        "details": details,
    }
    claim = replace(CLAIM, resume_mode="retry_publish")
    workspace = dependencies["adapter_factory"].return_value.workspace
    dependencies["assignment_payload"].return_value = CONTEXT | {
        "current_head_sha": "c" * 40
    }
    stage = Path("/stage")
    workspace.prepare_stage.return_value = (
        stage,
        {"context": {"current_head_sha": task.current_head_sha}},
    )
    workspace.validated_result.return_value = SimpleNamespace(head_sha="c" * 40)
    service = AgentExecutionService(**dependencies, require_ci_tracking=False)

    result = service.execute(claim, assignment, Mock())

    assert result.head_sha == "c" * 40
    calls = dependencies["adapter_factory"].return_value.engine.run_stage.call_args_list
    assert [call.args[2] for call in calls] == ["publish"]
    assert calls[0].args[1] == stage
    assert "current_head_sha" in calls[0].args[3]
    assert json.loads(calls[0].args[3])["context"]["current_head_sha"] == "c" * 40
    dependencies["adapter_factory"].return_value.engine.run_code.assert_not_called()
    dependencies["registry"].result.assert_not_called()
    dependencies["dispatch"].record_publish_retry_evidence.assert_called_once_with(
        claim.dispatch_id, claim.task_id, claim.input_sha, "c" * 40
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", WorkflowStatus.IN_REVIEW),
        ("completed_review_rounds", 1),
        ("base_sha", "c" * 40),
        ("current_head_sha", "c" * 40),
    ],
)
@pytest.mark.parametrize("omit_outer", [False, True])
def test_assignment_facts_must_match_before_effects(
    dependencies, field, value, omit_outer
):
    assignment = ASSIGNMENT.copy()
    if omit_outer:
        del assignment[field]
    else:
        assignment["details"] = replace(
            DETAILS,
            context=replace(DETAILS.context, task=replace(TASK, **{field: value})),
        )
    guard = Mock()
    adapters = dependencies["adapter_factory"].return_value
    service = AgentExecutionService(**dependencies, require_ci_tracking=True)

    with pytest.raises(InvalidApplicationRequestError, match="invalid agent execution"):
        service.execute(CLAIM, assignment, guard)

    assert all(not port.mock_calls for port in dependencies.values())
    assert not adapters.engine.mock_calls
    assert not adapters.workspace.mock_calls
    guard.assert_not_called()


@pytest.mark.parametrize(
    "claim",
    [replace(CLAIM, dispatch_id="invalid"), replace(CLAIM, input_sha="invalid")],
)
def test_invalid_runtime_identity_precedes_adapter_construction(dependencies, claim):
    service = AgentExecutionService(**dependencies, require_ci_tracking=True)
    with pytest.raises(
        RuntimeAdmissionError, match="invalid runtime request|40-character commit SHA"
    ) as error:
        service.execute(claim, ASSIGNMENT, Mock())
    if claim.input_sha == "invalid":
        assert error.value.__cause__ is None
        assert error.value.__suppress_context__
    dependencies["adapter_factory"].assert_not_called()
    dependencies["registry"].plan.assert_not_called()


def test_runtime_request_is_bound_to_claim_and_invalid_plan_cannot_pin_engine(
    dependencies,
):
    registry = dependencies["registry"]
    registry.plan.return_value = object()
    engine = dependencies["adapter_factory"].return_value.engine
    service = AgentExecutionService(**dependencies, require_ci_tracking=True)
    with pytest.raises(InvalidApplicationRequestError, match="invalid agent execution"):
        service.execute(CLAIM, ASSIGNMENT, Mock())
    request = registry.plan.call_args.args[0]
    assert (request.dispatch_id, request.input_sha) == (
        CLAIM.dispatch_id,
        CLAIM.input_sha,
    )
    engine.bind_engine.assert_not_called()
    dependencies["dispatch"].record_runtime_evidence.assert_not_called()


def test_explicit_ci_policy_does_not_read_ambient_environment(
    monkeypatch, dependencies
):
    dependencies.pop("ci")
    factory = dependencies["adapter_factory"]
    workspace = factory.return_value.workspace
    monkeypatch.setenv("WFC_CI_GATE_REQUIRED", "0")
    required = AgentExecutionService(**dependencies, require_ci_tracking=True)
    with pytest.raises(RuntimeContractError, match="CI tracking required"):
        required.execute(CLAIM, ASSIGNMENT, Mock())
    assert all(not port.mock_calls for port in dependencies.values())

    monkeypatch.setenv("WFC_CI_GATE_REQUIRED", "1")
    optional = AgentExecutionService(**dependencies, require_ci_tracking=False)
    workspace.prepare_stage.side_effect = RuntimeError("stage reached")
    with pytest.raises(RuntimeError, match="stage reached"):
        optional.execute(CLAIM, ASSIGNMENT, Mock())
    workspace.prepare_stage.assert_called_once_with(CLAIM, CONTEXT)
    assert dependencies["dispatch"].mock_calls == []


def test_ci_policy_must_be_explicit_boolean(dependencies):
    with pytest.raises(InvalidApplicationRequestError, match="explicit boolean"):
        AgentExecutionService(**dependencies, require_ci_tracking="0")
    assert all(not port.mock_calls for port in dependencies.values())


def test_terminal_cleanup_is_bound_to_the_same_dispatch_and_engine(dependencies):
    service = AgentExecutionService(**dependencies, require_ci_tracking=True)
    engine = dependencies["adapter_factory"].return_value.engine
    execution = AgentExecutionResult(CLAIM.dispatch_id, "c" * 40, engine)
    with pytest.raises(RuntimeContractError, match="differs from admitted Worker"):
        service.release_engine("other", execution)
    engine.release_engine.assert_not_called()
    service.release_engine(CLAIM.dispatch_id, execution)
    engine.release_engine.assert_called_once_with(CLAIM.dispatch_id)
