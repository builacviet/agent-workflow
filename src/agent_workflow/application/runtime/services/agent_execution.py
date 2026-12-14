"""Layer: Application
Responsibility: Coordinate claim-scoped agent execution, evidence and terminal cleanup.
Dependencies: Runtime operation ports, typed assignments, handoff and dispatch budget.
"""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeContractError,
)
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.context_brief import IWorkerContextCompiler
from agent_workflow.application.runtime.dtos import (
    RuntimePlan,
    RuntimeRequest,
    RuntimeSpec,
)
from agent_workflow.application.runtime.ports import (
    ICiTracking,
    IDispatchEvidence,
    IRuntimeEngine,
    IRuntimeRegistry,
    RuntimeAdapterFactory,
    RuntimeAdapters,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
    DispatchAssignment,
)
from agent_workflow.application.task.use_cases.register_task_handoff import (
    HandoffUseCaseProvider,
)
from agent_workflow.budget import check_deadline
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.task.handoff import HandoffRequest


@dataclass(frozen=True)
class AgentExecutionResult:
    dispatch_id: str
    head_sha: str
    engine: IRuntimeEngine


@contextmanager
def _phase(engine: IRuntimeEngine, dispatch_id: str) -> Iterator[None]:
    engine.require_leadership()
    try:
        yield
    finally:
        # An admitted phase may have launched even when it raises.
        engine.stop(dispatch_id)


class AgentExecutionService:
    def __init__(
        self,
        *,
        adapter_factory: RuntimeAdapterFactory,
        runtime_spec: Callable[[], RuntimeSpec],
        registry: IRuntimeRegistry,
        assignment_payload: Callable[[CoderAssignmentOutput], dict],
        dispatch: IDispatchEvidence,
        handoff_provider: HandoffUseCaseProvider,
        require_ci_tracking: bool,
        ci: ICiTracking | None = None,
        task_runtime_spec: Callable[[CoderAssignmentOutput], RuntimeSpec] | None = None,
        context_compiler: IWorkerContextCompiler | None = None,
    ) -> None:
        if type(require_ci_tracking) is not bool:
            raise InvalidApplicationRequestError("explicit boolean CI policy required")
        if (
            not callable(adapter_factory)
            or not callable(runtime_spec)
            or (task_runtime_spec is not None and not callable(task_runtime_spec))
            or not callable(getattr(registry, "plan", None))
            or not callable(getattr(registry, "approved_image_id", None))
            or not callable(getattr(registry, "result", None))
            or not callable(assignment_payload)
            or not callable(getattr(dispatch, "record_runtime_evidence", None))
            or not callable(handoff_provider)
            or (ci is not None and not callable(getattr(ci, "execute", None)))
            or (
                context_compiler is not None
                and not callable(getattr(context_compiler, "compile_and_stage", None))
            )
        ):
            raise TypeError(
                "Worker requires injected runtime, workflow and evidence operations"
            )
        self._adapter_factory = adapter_factory
        self._runtime_spec = runtime_spec
        self._task_runtime_spec = task_runtime_spec
        self._registry = registry
        self._assignment_payload = assignment_payload
        self._dispatch = dispatch
        self._handoff_provider = handoff_provider
        self._require_ci_tracking = require_ci_tracking
        self._ci = ci
        self._context_compiler = context_compiler

    def execute(
        self,
        claim: DispatchClaim,
        assignment: DispatchAssignment,
        guard: Callable[[], None],
    ) -> AgentExecutionResult:
        if not (
            isinstance(claim, DispatchClaim)
            and type(claim.identity) is DispatchIdentity
            and isinstance(assignment, dict)
            and isinstance(claim.task_id, str)
            and claim.task_id.strip()
            and claim.task_id == claim.task_id.strip()
            and claim.task_id == assignment.get("task_id")
            and isinstance(details := assignment.get("details"), CoderAssignmentOutput)
            and isinstance(details.context, GetReviewContextOutput)
            and isinstance(task := details.context.task, ReviewTask)
            and claim.task_id == task.task_id
            and "status" in assignment
            and assignment["status"] == task.status
            and "completed_review_rounds" in assignment
            and assignment["completed_review_rounds"] == task.completed_review_rounds
            and "base_sha" in assignment
            and assignment["base_sha"] == task.base_sha
            and "current_head_sha" in assignment
            and assignment["current_head_sha"] == task.current_head_sha
            and callable(guard)
        ):
            raise InvalidApplicationRequestError("invalid agent execution input")
        if self._require_ci_tracking and self._ci is None:
            raise RuntimeContractError("CI tracking required but not configured")
        guard()
        check_deadline()
        spec = (
            self._task_runtime_spec(details)
            if self._task_runtime_spec is not None
            else self._runtime_spec()
        )
        request = RuntimeRequest(
            spec=spec,
            role="dev",
            phase="code",
            dispatch_id=claim.dispatch_id,
            input_sha=claim.input_sha,
            required_capabilities=frozenset({"workspace-write"}),
        )
        adapters = self._adapter_factory(guard)
        engine = adapters.engine
        engine.require_leadership()
        context = self._assignment_payload(details)
        plan = self._registry.plan(request)
        if not isinstance(plan, RuntimePlan):
            raise InvalidApplicationRequestError("invalid agent execution input")
        approved_image_id = self._registry.approved_image_id(request)
        engine.validate_image(approved_image_id)
        with engine.bind_engine(claim.dispatch_id):
            head_sha = self._execute_phases(
                adapters, claim, context, request, plan, approved_image_id
            )
        return AgentExecutionResult(claim.dispatch_id, head_sha, engine)

    def _execute_phases(
        self,
        adapters: RuntimeAdapters,
        claim: DispatchClaim,
        context: dict,
        request: RuntimeRequest,
        plan: RuntimePlan,
        approved_image_id: str | None,
    ) -> str:
        engine, workspace = adapters.engine, adapters.workspace
        dispatch_id = claim.dispatch_id
        engine.require_leadership()
        stage, envelope = workspace.prepare_stage(claim, context)
        prepare_input = json.dumps(envelope)
        with _phase(engine, dispatch_id):
            engine.run_stage(claim, stage, "prepare", prepare_input)
        source = workspace.source(stage)
        baseline = workspace.source_manifest(source)
        brief_note = ""
        if (
            self._context_compiler is not None
            and isinstance(source, Path)
            and isinstance(stage, Path)
            and source.is_dir()
            and stage.is_dir()
        ):
            write_paths = (
                envelope.get("write_paths") or context.get("allowed_write_paths") or ()
            )
            brief_path, brief = self._context_compiler.compile_and_stage(
                source, stage, context, write_paths
            )
            brief_summary = {
                "brief_file": brief_path.name,
                "context_files": len(brief.context_files),
                "mapped_test_paths": list(brief.mapped_test_paths),
                "truncated": brief.truncated,
            }
            brief_note = (
                " Pre-compiled context brief staged at "
                f"{brief_path.name}: {json.dumps(brief_summary, sort_keys=True)}"
            )
        prompt = (
            "Implement only this authorized task; do not commit/push/approve."
            + brief_note
            + "\n"
            + json.dumps(context)
        )
        engine.require_leadership()
        engine.assert_engine(dispatch_id)
        with _phase(engine, dispatch_id):
            output, observed_image_id = engine.run_code(
                claim, source, plan, request, prompt, approved_image_id
            )
            runtime_result = self._registry.result(
                request, output, observed_image_id=observed_image_id
            )
        tested_digest = workspace.source_digest(source)
        current = workspace.source_manifest(source)
        changed = sorted(
            path
            for path in baseline.keys() | current.keys()
            if baseline.get(path) != current.get(path)
        )
        write_paths = envelope.get("write_paths")
        if (
            not isinstance(write_paths, list)
            or not write_paths
            or not all(isinstance(path, str) and path for path in write_paths)
        ):
            raise RuntimeContractError("test requires authorized write paths")
        context_paths = context.get("context_paths", ())
        if not isinstance(context_paths, (list, tuple)):
            raise RuntimeContractError("invalid task context paths")
        required_tests = sorted(
            {
                path
                for path in (*write_paths, *context_paths)
                if isinstance(path, str)
                and path.startswith("tests/")
                and path.endswith(".py")
            }
        )
        test_request = json.dumps(
            {
                "changed_files": changed,
                "allowed_write_paths": write_paths,
                "requested_tests": required_tests,
            }
        )
        with _phase(engine, dispatch_id):
            test_output = engine.run_stage(claim, source, "test", test_request)
        workspace.check_source_digest(source, tested_digest)
        try:
            test_result = json.loads(test_output)
            targets = test_result["tests_run"]
            summary = test_result["compact_output"]
            if (
                test_result["passed"] is not True
                or type(test_result["exit_code"]) is not int
                or test_result["exit_code"] != 0
                or not isinstance(targets, list)
                or not targets
                or not all(isinstance(target, str) and target for target in targets)
                or not set(required_tests).issubset(targets)
                or not isinstance(summary, str)
                or not summary
            ):
                raise ValueError("invalid verification result")
        except (ValueError, TypeError, KeyError, UnicodeDecodeError):
            raise RuntimeContractError(
                "scoped verification failed or returned invalid evidence"
            ) from None
        test_summary = json.dumps(
            {"targets": targets, "result": summary}, ensure_ascii=True
        )
        envelope["test_summary"] = test_summary
        publish_input = json.dumps(envelope)
        with _phase(engine, dispatch_id):
            engine.run_stage(claim, stage, "publish", publish_input)
        result = workspace.validated_result(stage, claim, context)
        check_deadline()
        engine.require_leadership()
        self._dispatch.record_runtime_evidence(
            dispatch_id,
            claim.task_id,
            claim.input_sha,
            request.spec.runtime,
            runtime_result.declared_runtime_version,
            runtime_result.observed_image_id,
            runtime_result.telemetry,
            tested_digest,
            result.head_sha,
        )
        engine.require_leadership()
        handoff_request = HandoffRequest(
            claim.task_id,
            context["repository"],
            context["branch"],
            context["base_sha"],
            result.head_sha,
            envelope["handoff_path"],
            test_summary + "; worker PR: " + result.pr_url,
        )
        with self._handoff_provider() as handoff:
            handoff.execute(handoff_request)
        # CI remains BLOCKED until the separate Controller re-verifies HEAD.
        if self._require_ci_tracking and self._ci is not None:
            engine.require_leadership()
            self._ci.execute(
                claim.task_id,
                int(result.pr_url.rsplit("/", 1)[1]),
                result.head_sha,
            )
        engine.require_leadership()
        return result.head_sha

    def release_engine(self, dispatch_id: str, execution: AgentExecutionResult) -> None:
        """Clear only the pin for this successful, now terminal dispatch."""
        if execution.dispatch_id != dispatch_id:
            raise RuntimeContractError("terminal dispatch differs from admitted Worker")
        execution.engine.release_engine(dispatch_id)
