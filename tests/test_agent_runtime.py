"""Offline characterization of the injected trusted runtime coordinator."""

from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.dtos import (
    RuntimePlan,
    RuntimeSpec,
    WorkerResult,
)
from agent_workflow.application.runtime.ports import PublishedResult, RuntimeAdapters
from agent_workflow.application.runtime.services.agent_execution import (
    AgentExecutionService,
    _select_scoped_test_targets,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.infrastructure.runtime.worker_payload import (
    worker_assignment_payload,
)

CLAIM = DispatchClaim(
    "a" * 32,
    "TASK",
    "b" * 40,
    9_999_999_999,
    0,
    identity=DispatchIdentity(1, 2, "fixture-app", 123),
)
CONTEXT = {
    "task_id": CLAIM.task_id,
    "repository": REPOSITORY,
    "branch": "codex/test",
    "base_sha": CLAIM.input_sha,
}
HEAD = "c" * 40


def assignment_for(context):
    task = ReviewTask(
        task_id=context["task_id"],
        repository=context.get("repository", REPOSITORY),
        branch=context.get("branch", "codex/test"),
        base_sha=context["base_sha"],
        current_head_sha=context.get("current_head_sha"),
        requested_effort="medium",
        require_verified_effort=0,
        max_review_rounds=2,
        completed_review_rounds=context.get("completed_review_rounds", 0),
        status=WorkflowStatus(context.get("status", "AWAITING_HANDOFF")),
        created_at=0,
        updated_at=0,
        context_paths=(),
        spec_json=json.dumps(context),
    )
    return {
        "task_id": task.task_id,
        "base_sha": task.base_sha,
        "current_head_sha": task.current_head_sha,
        "completed_review_rounds": task.completed_review_rounds,
        "status": task.status,
        "details": CoderAssignmentOutput(
            GetReviewContextOutput(task, 1, 2, None, None, (), ()), ()
        ),
    }


class FakeDispatch:
    def __init__(self, calls: list) -> None:
        self.calls = calls

    def is_pre_launch(self, dispatch_id: str) -> bool:
        self.calls.append(("is_pre_launch", dispatch_id))
        return False

    def retire_pre_launch(self, dispatch_id: str) -> None:
        self.calls.append(("retire_pre_launch", dispatch_id))

    def record_runtime_evidence(self, *args) -> None:
        self.calls.append(("evidence", *args))


class FakeCi:
    def __init__(self, calls: list) -> None:
        self.calls = calls

    def execute(self, *args) -> None:
        self.calls.append(("ci", *args))


class FakeRuntime:
    def __init__(self, calls: list, fail_at: str | None = None) -> None:
        self.calls = calls
        self.fail_at = fail_at
        self.payloads = {}
        self._code_completed = False

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if name == self.fail_at:
            raise RuntimeError(f"uncertain {name}")

    def prepare_stage(self, claim, context):
        self._call("stage")
        return Path("/synthetic"), {
            "context": context,
            "handoff_path": "docs/handoff.md",
            "write_paths": ["tests/test_pilot_smoke.py"],
        }

    def run_stage(self, claim, stage, mode, prompt="", *, code_plan=None):
        self._call(mode)
        self.payloads[mode] = prompt
        return b""

    def stop(self, dispatch_id):
        self._call("stop")

    def source(self, stage):
        self._call("source")
        return stage / "source"

    def assert_engine(self, dispatch_id):
        self._call("engine")

    def run_code(self, claim, source, plan, request, prompt, approved_image_id):
        self._call("code")
        self.payloads["code"] = prompt
        self._code_completed = True
        assert request.dispatch_id == claim.dispatch_id
        assert request.input_sha == claim.input_sha
        if request.spec.runtime == "codex":
            from agent_workflow.contracts.agent_runtime import (
                AgentSpec,
                ExecuteAgentResponse,
                encode_response,
            )

            return encode_response(
                ExecuteAgentResponse(
                    1,
                    request.dispatch_id,
                    request.input_sha,
                    AgentSpec(
                        request.spec.runtime,
                        request.spec.provider,
                        request.spec.model,
                        request.spec.effort,
                    ),
                    "0.161.0",
                    0,
                )
            ).encode(), approved_image_id
        return b"", None

    def source_digest(self, source):
        self._call("digest" if self._code_completed else "before_digest")
        return "d" * 64 if self._code_completed else "b" * 64

    def check_source_digest(self, source, expected):
        self._call("verify_digest")
        assert expected == "d" * 64

    def validated_result(self, stage, claim, context):
        self._call("validate_result")
        return PublishedResult(HEAD, "https://github.com/example/repo/pull/7")

    def require_leadership(self):
        pass

    def validate_image(self, approved_image_id):
        assert approved_image_id in (None, "sha256:" + "2" * 64)

    def bind_engine(self, dispatch_id):
        return nullcontext()

    def release_engine(self, dispatch_id):
        self._call("release_engine")


def make_service(
    runtime, dispatch, ci=None, leadership_guard=None, *, require_ci_tracking
):
    if leadership_guard is not None:

        def require_leadership():
            if leadership_guard() is not True:
                raise PermissionError("runtime leadership guard rejected execution")

        runtime.require_leadership = require_leadership
    registry = Mock()
    registry.plan.return_value = RuntimePlan(("agent",))
    registry.approved_image_id.return_value = None
    registry.result.side_effect = lambda request, *_args, **_kwargs: WorkerResult(
        request=request, declared_runtime_version="1"
    )
    handoff = Mock()
    handoff.execute.side_effect = lambda _: runtime._call("handoff")
    return AgentExecutionService(
        adapter_factory=lambda _guard: RuntimeAdapters(runtime, runtime),
        runtime_spec=lambda: RuntimeSpec("fake", "fixture", "model"),
        registry=registry,
        assignment_payload=worker_assignment_payload,
        dispatch=dispatch,
        handoff_provider=lambda: nullcontext(handoff),
        ci=ci,
        require_ci_tracking=require_ci_tracking,
    )


def run(runtime: AgentExecutionService):
    return runtime.execute(CLAIM, assignment_for(CONTEXT), lambda: None).head_sha


def test_stage_order_and_injected_evidence_ci():
    calls = []
    fake = FakeRuntime(calls)
    runtime = make_service(
        fake, FakeDispatch(calls), FakeCi(calls), require_ci_tracking=True
    )
    assert run(runtime) == HEAD
    assert json.loads(fake.payloads["test"]) == {
        "targets": ["tests/test_pilot_smoke.py"]
    }
    assert (
        "tests/test_pilot_smoke.py"
        in json.loads(fake.payloads["publish"])["test_summary"]
    )
    assert calls == [
        "stage",
        "prepare",
        "stop",
        "source",
        "engine",
        "before_digest",
        "code",
        "stop",
        "digest",
        "test",
        "stop",
        "verify_digest",
        "publish",
        "stop",
        "validate_result",
        (
            "evidence",
            CLAIM.dispatch_id,
            "TASK",
            CLAIM.input_sha,
            "fake",
            "1",
            None,
            "UNVERIFIED",
            "d" * 64,
            HEAD,
        ),
        "handoff",
        ("ci", "TASK", 7, HEAD),
    ]


@pytest.mark.parametrize(
    "failure", ["prepare", "code", "test", "publish", "validate_result"]
)
def test_stage_failure_propagates_and_cleans_up(failure):
    calls = []
    runtime = make_service(
        FakeRuntime(calls, fail_at=failure),
        FakeDispatch(calls),
        require_ci_tracking=False,
    )
    with pytest.raises(RuntimeError, match=f"uncertain {failure}"):
        run(runtime)
    if failure == "validate_result":
        assert calls[-3:] == ["publish", "stop", "validate_result"]
    else:
        assert calls[-2:] == [failure, "stop"]
    assert "handoff" not in calls
    assert not any(isinstance(call, tuple) and call[0] == "evidence" for call in calls)
    assert calls.count("publish") <= 1


def test_leadership_guard_fails_closed_before_stage():
    calls = []
    runtime = make_service(
        FakeRuntime(calls),
        FakeDispatch(calls),
        leadership_guard=lambda: False,
        require_ci_tracking=False,
    )
    with pytest.raises(PermissionError, match="leadership guard"):
        run(runtime)
    assert calls == []


def test_required_ci_port_fails_closed():
    calls = []
    runtime = make_service(
        FakeRuntime(calls), FakeDispatch(calls), require_ci_tracking=True
    )
    with pytest.raises(RuntimeError, match="CI tracking required"):
        run(runtime)
    assert calls == []


def test_leadership_loss_during_evidence_blocks_handoff_and_ci():
    calls = []
    owns_lock = [True]
    dispatch = FakeDispatch(calls)
    record = dispatch.record_runtime_evidence

    def lose_lock_after_evidence(*args):
        record(*args)
        owns_lock[0] = False

    dispatch.record_runtime_evidence = lose_lock_after_evidence
    runtime = make_service(
        FakeRuntime(calls),
        dispatch,
        FakeCi(calls),
        leadership_guard=lambda: owns_lock[0],
        require_ci_tracking=True,
    )
    with pytest.raises(PermissionError, match="leadership guard"):
        run(runtime)
    assert any(isinstance(call, tuple) and call[0] == "evidence" for call in calls)
    assert "handoff" not in calls
    assert not any(isinstance(call, tuple) and call[0] == "ci" for call in calls)
    assert calls.count("publish") == 1
    assert calls.count("stop") == 4


@pytest.mark.parametrize("failed_port", ["evidence", "ci"])
def test_state_port_exception_propagates_without_republish(failed_port):
    calls = []
    dispatch = FakeDispatch(calls)
    ci = FakeCi(calls)

    if failed_port == "evidence":

        def fail_evidence(*args):
            raise RuntimeError("evidence unavailable")

        dispatch.record_runtime_evidence = fail_evidence
    else:

        def fail_ci(*args):
            raise RuntimeError("ci unavailable")

        ci.execute = fail_ci

    runtime = make_service(FakeRuntime(calls), dispatch, ci, require_ci_tracking=True)
    with pytest.raises(RuntimeError, match=f"{failed_port} unavailable"):
        run(runtime)
    assert calls.count("publish") == 1
    assert calls.count("stop") == 4


@pytest.mark.parametrize(
    ("lose_after", "denied"),
    [
        ("stage", "prepare"),
        ("source", "engine"),
        ("engine", "code"),
        ("digest", "test"),
        ("verify_digest", "publish"),
        ("validate_result", "evidence"),
        ("evidence", "handoff"),
        ("handoff", "ci"),
        ("ci", None),
    ],
)
def test_leadership_loss_fences_each_material_boundary(lose_after, denied):
    calls = []
    denied_checks = []

    def guard():
        events = [entry[0] if isinstance(entry, tuple) else entry for entry in calls]
        if lose_after in events:
            denied_checks.append(events)
            return False
        return True

    runtime = make_service(
        FakeRuntime(calls),
        FakeDispatch(calls),
        FakeCi(calls),
        guard,
        require_ci_tracking=True,
    )
    with pytest.raises(PermissionError, match="leadership guard"):
        run(runtime)

    events = [entry[0] if isinstance(entry, tuple) else entry for entry in calls]
    assert denied_checks == [events]
    assert events[-1] == lose_after
    assert denied not in events
    assert events.count("stop") == sum(
        events.count(phase) for phase in ("prepare", "code", "test", "publish")
    )


@pytest.mark.parametrize("failure", [TimeoutError, KeyboardInterrupt])
def test_in_flight_phase_ends_on_deadline_or_cancellation(failure):
    calls = []
    owns_lock = True
    host = FakeRuntime(calls)

    def interrupt(*args):
        nonlocal owns_lock
        calls.append("code")
        owns_lock = False
        raise failure

    host.run_code = interrupt
    runtime = make_service(
        host,
        FakeDispatch(calls),
        leadership_guard=lambda: owns_lock,
        require_ci_tracking=False,
    )
    with pytest.raises(failure):
        run(runtime)
    assert calls[-2:] == ["code", "stop"]
    assert calls.count("stop") == 2
    assert "test" not in calls


def test_uncertain_cleanup_is_not_retried():
    calls = []
    runtime = make_service(
        FakeRuntime(calls, fail_at="stop"),
        FakeDispatch(calls),
        require_ci_tracking=False,
    )
    with pytest.raises(RuntimeError, match="uncertain stop"):
        run(runtime)
    assert calls == ["stage", "prepare", "stop"]


@pytest.mark.parametrize(
    "values",
    [
        (True, 2, "fixture-app", 123),
        (0, 2, "fixture-app", 123),
        (2**63, 2, "fixture-app", 123),
        (1, 2, "bad slug", 123),
        (1, 2, "x" * 101, 123),
    ],
)
def test_dispatch_identity_rejects_invalid_values(values):
    from agent_workflow.domain.exceptions import BusinessRuleError

    with pytest.raises(BusinessRuleError):
        DispatchIdentity(*values)


def test_workspace_uses_claim_identity_and_rejects_changed_config(tmp_path):
    from agent_workflow.application.exceptions import (
        RuntimeContractError,
    )
    from agent_workflow.infrastructure.config.resolved_controller import (
        WorkerSettings,
        WorkerTaskSettings,
    )
    from agent_workflow.infrastructure.runtime.workspace import RuntimeWorkspace

    config = WorkerSettings(
        tasks={
            "TASK": WorkerTaskSettings(
                worktree=str(tmp_path),
                write_paths=("src",),
                handoff_path="src/handoff.md",
            )
        },
        app_id=1,
        installation_id=2,
        app_slug="fixture-app",
        bot_id=123,
    )
    workspace = RuntimeWorkspace(config)
    stage, envelope = workspace.prepare_stage(CLAIM, CONTEXT)
    assert (
        envelope["app_id"],
        envelope["installation_id"],
        envelope["app_slug"],
        envelope["bot_id"],
    ) == (1, 2, "fixture-app", 123)
    assert stage.exists()
    mismatched = RuntimeWorkspace(config.model_copy(update={"app_id": 4}))
    with pytest.raises(RuntimeContractError, match="differs from claim"):
        mismatched.prepare_stage(CLAIM, CONTEXT)


@pytest.mark.parametrize(
    ("handoff_path", "expected_exc", "match"),
    [
        ("../handoff.md", RuntimeContractError, "unsafe handoff_path"),
        ("/abs/handoff.md", RuntimeContractError, "unsafe handoff_path"),
        (".git/handoff.md", RuntimeContractError, "unsafe handoff_path"),
        ("src/secret.pem", RuntimeContractError, "unsafe handoff_path"),
        ("docs/handoff.md", RuntimeAdmissionError, "unauthorized handoff path"),
    ],
)
def test_workspace_prepare_stage_rejects_unsafe_or_unauthorized_handoff_path(
    tmp_path, handoff_path, expected_exc, match
):
    from agent_workflow.infrastructure.config.resolved_controller import (
        WorkerSettings,
        WorkerTaskSettings,
    )
    from agent_workflow.infrastructure.runtime.workspace import RuntimeWorkspace

    config = WorkerSettings(
        tasks={
            "TASK": WorkerTaskSettings(
                worktree=str(tmp_path),
                write_paths=("src",),
                handoff_path=handoff_path,
            )
        },
        app_id=1,
        installation_id=2,
        app_slug="fixture-app",
        bot_id=123,
    )
    workspace = RuntimeWorkspace(config)
    with pytest.raises(expected_exc, match=match):
        workspace.prepare_stage(CLAIM, CONTEXT)
    assert not (tmp_path / ".runtime").exists()


def test_no_targets_falls_back_to_architecture_boundary():
    calls = []

    class NoTargets(FakeRuntime):
        def prepare_stage(self, claim, context):
            stage, envelope = super().prepare_stage(claim, context)
            envelope["write_paths"] = ["src/foo.py"]
            return stage, envelope

    runtime = make_service(
        NoTargets(calls), FakeDispatch(calls), require_ci_tracking=False
    )
    run(runtime)
    assert "test" in calls and "publish" in calls


def test_empty_scoped_test_targets_fails_closed_before_publish(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    calls = []

    class EmptyTargetsRuntime(FakeRuntime):
        def prepare_stage(self, claim, context):
            _, envelope = super().prepare_stage(claim, context)
            envelope["write_paths"] = ["src/foo.py"]
            return tmp_path, envelope

        def source(self, stage):
            self._call("source")
            return source

    fake = EmptyTargetsRuntime(calls)
    runtime = make_service(fake, FakeDispatch(calls), require_ci_tracking=False)
    with pytest.raises(
        RuntimeContractError, match="no scoped test targets resolved for dispatch"
    ) as exc_info:
        run(runtime)
    assert getattr(exc_info.value, "dispatch_stage", None) == "test"
    assert "test" not in calls
    assert "publish" not in calls
    assert "handoff" not in calls


def test_select_scoped_targets_rejects_unsafe_and_missing(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_ok.py").touch()
    assert _select_scoped_test_targets(
        tmp_path,
        ["tests/test_ok.py", "tests/test_missing.py", "tests/../test_bad.py"],
        ["tests/test_*.py", "tests/test_ok.py"],
        [],
    ) == ("tests/test_ok.py",)


def test_mapped_targets_are_passed_to_test_stage(tmp_path):
    source = tmp_path / "source"
    (source / "tests").mkdir(parents=True)
    (source / "tests/test_pilot_smoke.py").touch()
    (source / "tests/test_mapped.py").touch()
    calls = []

    class MappedRuntime(FakeRuntime):
        def prepare_stage(self, claim, context):
            _, envelope = super().prepare_stage(claim, context)
            return tmp_path, envelope

        def source(self, stage):
            self._call("source")
            return source

    fake = MappedRuntime(calls)
    runtime = make_service(fake, FakeDispatch(calls), require_ci_tracking=False)
    compiler = Mock()
    compiler.compile_and_stage.return_value = (
        tmp_path / "brief.json",
        type(
            "Brief",
            (),
            {
                "context_files": (),
                "mapped_test_paths": ("tests/test_mapped.py",),
                "truncated": False,
            },
        )(),
    )
    runtime._context_compiler = compiler
    assert run(runtime) == HEAD
    assert json.loads(fake.payloads["test"]) == {
        "targets": ["tests/test_mapped.py", "tests/test_pilot_smoke.py"]
    }


@pytest.mark.parametrize(
    ("fail_at", "expected_stage"),
    [
        ("prepare", "prepare"),
        ("code", "code"),
        ("test", "test"),
        ("publish", "publish"),
        ("validate_result", "finalize"),
    ],
)
def test_execute_phases_attaches_dispatch_stage_preserving_exception_type(
    fail_at, expected_stage
):
    calls = []
    runtime = make_service(
        FakeRuntime(calls, fail_at=fail_at),
        FakeDispatch(calls),
        require_ci_tracking=False,
    )
    with pytest.raises(RuntimeError, match=f"uncertain {fail_at}") as exc_info:
        run(runtime)
    assert getattr(exc_info.value, "dispatch_stage", None) == expected_stage


def test_agent_execution_code_prompt_isolated_worker_header():
    calls = []
    fake = FakeRuntime(calls)
    runtime = make_service(fake, FakeDispatch(calls), require_ci_tracking=False)
    assert run(runtime) == HEAD
    header, payload = fake.payloads["code"].split("\n", 1)
    assert "isolated worker container without .git" in header
    assert "follow only the JSON task payload" in header
    assert "AGENTS.md" in header
    assert "allowed_write_paths" in header
    assert (
        "tests, commit, and Draft PR are handled separately by the Controller" in header
    )
    assert json.loads(payload)["task_id"] == "TASK"


def test_agent_execution_rejects_no_source_changes_at_code_stage():
    calls = []

    class NoChangeRuntime(FakeRuntime):
        def source_digest(self, source):
            self._call("digest")
            return "b" * 64

    fake = NoChangeRuntime(calls)
    runtime = make_service(fake, FakeDispatch(calls), require_ci_tracking=False)
    with pytest.raises(
        RuntimeContractError, match="coder completed without source changes"
    ) as exc_info:
        run(runtime)
    assert getattr(exc_info.value, "dispatch_stage", None) == "code"
    assert "test" not in calls
    assert "publish" not in calls


def test_workspace_prepare_stage_auto_creates_dynamic_worktree(tmp_path):
    from agent_workflow.infrastructure.config.resolved_controller import WorkerSettings
    from agent_workflow.infrastructure.runtime.workspace import RuntimeWorkspace

    wt_root = tmp_path / "worktrees"
    wt_root.mkdir()
    config = WorkerSettings(
        tasks={},
        worktrees_root=str(wt_root),
        app_id=1,
        installation_id=2,
        app_slug="fixture-app",
        bot_id=123,
    )
    dynamic_context = dict(
        CONTEXT,
        task_id="AUTO-01",
        allowed_write_paths=["src"],
        handoff_path="src/handoff.md",
    )
    workspace = RuntimeWorkspace(config)
    stage, envelope = workspace.prepare_stage(CLAIM, dynamic_context)
    expected_worktree = wt_root / "AUTO-01"
    assert expected_worktree.is_dir()
    assert not (expected_worktree / ".git").exists()
    assert stage == expected_worktree / ".runtime" / "dispatch" / CLAIM.dispatch_id
    assert stage.is_dir()
    assert envelope["context"]["task_id"] == "AUTO-01"
    # Idempotent when directory already exists on subsequent rounds.
    from dataclasses import replace

    claim2 = replace(CLAIM, dispatch_id="b" * 32)
    stage2, _ = workspace.prepare_stage(claim2, dynamic_context)
    assert stage2 == expected_worktree / ".runtime" / "dispatch" / claim2.dispatch_id
    assert stage2.is_dir()


def test_workspace_prepare_stage_dynamic_rejects_linked_worktrees_root_or_parent(
    tmp_path, monkeypatch
):
    import agent_workflow.infrastructure.runtime.workspace as ws_mod
    from agent_workflow.infrastructure.config.resolved_controller import (
        WorkerSettings,
        WorkerTaskSettings,
    )

    wt_root = tmp_path / "worktrees"
    wt_root.mkdir()
    config = WorkerSettings(
        tasks={},
        worktrees_root=str(wt_root),
        app_id=1,
        installation_id=2,
        app_slug="fixture-app",
        bot_id=123,
    )
    dynamic_context = dict(
        CONTEXT,
        task_id="AUTO-01",
        allowed_write_paths=["src"],
        handoff_path="src/handoff.md",
    )
    workspace = ws_mod.RuntimeWorkspace(config)
    monkeypatch.setattr(ws_mod, "is_linked", lambda path: path == wt_root)
    monkeypatch.setattr(
        ws_mod,
        "resolve_dynamic_task_settings",
        lambda _cfg, _tid, _ctx: WorkerTaskSettings(
            worktree=str(wt_root / "AUTO-01"),
            write_paths=("src",),
            handoff_path="src/handoff.md",
        ),
    )
    with pytest.raises(RuntimeContractError, match="worktrees_root"):
        workspace.prepare_stage(CLAIM, dynamic_context)
    assert not (wt_root / "AUTO-01").exists()


def test_workspace_prepare_stage_dynamic_rejects_escaping_worktree(
    tmp_path, monkeypatch
):
    import agent_workflow.infrastructure.runtime.workspace as ws_mod
    from agent_workflow.infrastructure.config.resolved_controller import (
        WorkerSettings,
        WorkerTaskSettings,
    )

    wt_root = tmp_path / "worktrees"
    wt_root.mkdir()
    outside = tmp_path / "outside"
    config = WorkerSettings(
        tasks={},
        worktrees_root=str(wt_root),
        app_id=1,
        installation_id=2,
        app_slug="fixture-app",
        bot_id=123,
    )
    dynamic_context = dict(
        CONTEXT,
        task_id="AUTO-01",
        allowed_write_paths=["src"],
        handoff_path="src/handoff.md",
    )
    workspace = ws_mod.RuntimeWorkspace(config)
    monkeypatch.setattr(
        ws_mod,
        "resolve_dynamic_task_settings",
        lambda _cfg, _tid, _ctx: WorkerTaskSettings(
            worktree=str(outside),
            write_paths=("src",),
            handoff_path="src/handoff.md",
        ),
    )
    with pytest.raises(RuntimeContractError, match="escapes worktrees_root"):
        workspace.prepare_stage(CLAIM, dynamic_context)
    assert not outside.exists()


def test_workspace_prepare_stage_static_task_still_requires_existing_worktree(tmp_path):
    from agent_workflow.infrastructure.config.resolved_controller import (
        WorkerSettings,
        WorkerTaskSettings,
    )
    from agent_workflow.infrastructure.runtime.workspace import RuntimeWorkspace

    missing = tmp_path / "missing-static"
    config = WorkerSettings(
        tasks={
            "TASK": WorkerTaskSettings(
                worktree=str(missing),
                write_paths=("src",),
                handoff_path="src/handoff.md",
            )
        },
        app_id=1,
        installation_id=2,
        app_slug="fixture-app",
        bot_id=123,
    )
    workspace = RuntimeWorkspace(config)
    with pytest.raises(FileNotFoundError):
        workspace.prepare_stage(CLAIM, CONTEXT)
    assert not missing.exists()
