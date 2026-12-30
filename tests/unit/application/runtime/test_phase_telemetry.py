"""Unit tests for phase_started/phase_completed telemetry and Grafana dashboard validation."""

from __future__ import annotations

import io
import json
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import (
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.application.review.bundle import (
    ReviewExecutionRequest,
    ReviewVerdictPayload,
)
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.dtos import (
    RuntimePlan,
    RuntimeRequest,
    RuntimeSpec,
    WorkerResult,
)
from agent_workflow.application.runtime.phase_telemetry import classify_phase_outcome
from agent_workflow.application.runtime.ports import RuntimeAdapters
from agent_workflow.application.runtime.services.agent_execution import (
    AgentExecutionService,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
)
from agent_workflow.contracts.agent_runtime import (
    WIRE_VERSION,
    AgentSpec,
    ExecuteAgentRequest,
    ExecuteAgentResponse,
    decode_response,
    encode_request,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.infrastructure.config.controller_settings import (
    AgentSettings,
    CredentialSettings,
)
from agent_workflow.infrastructure.logging.structured_logger import JsonlFormatter
from agent_workflow.infrastructure.review.docker_reviewer import (
    EphemeralDockerReviewExecutor,
)
from agent_workflow.infrastructure.runtime.plugin_helpers import (
    validate_worker_receipt,
)
from agent_workflow.workers.agent_runtime.application.cli_usage_parser import (
    CliUsageMetrics,
)
from agent_workflow.workers.agent_runtime.interfaces import cli as worker_cli

SECRET_PROMPT = "SUPER_SECRET_PROMPT_CANARY ghp_SecretCanary123456"


@pytest.mark.parametrize(
    "stderr_tail",
    ["outcome=timeout", "deadline", "outcome=timeout; worker deadline exceeded"],
)
def test_classify_phase_outcome_ignores_timeout_words_in_failed_test_output(
    stderr_tail: str,
) -> None:
    exc = RuntimeExecutionError("test command failed")
    setattr(exc, "container_returncode", 1)
    setattr(exc, "stderr_tail", stderr_tail)

    assert classify_phase_outcome(exc) == "failed"


@pytest.mark.parametrize(
    "exc",
    [
        TimeoutError("dispatch deadline exceeded"),
        subprocess.TimeoutExpired(cmd=["docker"], timeout=10),
        RuntimeExecutionError("runtime deadline or output budget exceeded"),
    ],
)
def test_classify_phase_outcome_keeps_real_runtime_timeouts(
    exc: BaseException,
) -> None:
    assert classify_phase_outcome(exc) == "timeout"


def _claim() -> DispatchClaim:
    return DispatchClaim(
        task_id="SH-06-4",
        dispatch_id="a" * 32,
        input_sha="b" * 40,
        identity=DispatchIdentity(1, 2, "bot", 3),
        round_number=1,
        deadline=9_999_999_999.0,
    )


def _assignment(claim: DispatchClaim) -> dict[str, object]:
    task = ReviewTask(
        task_id=claim.task_id,
        repository="org/repo",
        branch="codex/sh-06-4",
        base_sha="0" * 40,
        current_head_sha="1" * 40,
        requested_effort="medium",
        require_verified_effort=0,
        max_review_rounds=2,
        completed_review_rounds=0,
        status=WorkflowStatus.READY,
        created_at=0,
        updated_at=0,
        context_paths=(),
        spec_json="{}",
    )
    ctx = GetReviewContextOutput(task, 1, 2, None, None, (), ())
    details = CoderAssignmentOutput(ctx, ())
    return {
        "task_id": claim.task_id,
        "status": WorkflowStatus.READY,
        "completed_review_rounds": 0,
        "base_sha": "0" * 40,
        "current_head_sha": "1" * 40,
        "details": details,
    }


def _build_service(
    tmp_path: Path,
    *,
    fail_test_timeout: bool = False,
    code_output: bytes = b"{}",
):
    source = tmp_path / "source"
    tests_dir = source / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_sample.py").write_text(
        "def test_ok(): assert True\n", encoding="utf-8"
    )
    stage = tmp_path / "stage"
    stage.mkdir()

    spec = RuntimeSpec("agy", "google", "gemini-4-hydrogen-medium", "medium")
    digests = iter(["digest_before", "digest_after", "digest_after"])

    engine = Mock()
    engine.assert_engine = Mock()
    engine.phase.return_value.__enter__ = Mock(return_value=None)
    engine.phase.return_value.__exit__ = Mock(return_value=False)
    engine.bind_engine.return_value.__enter__ = Mock(return_value=None)
    engine.bind_engine.return_value.__exit__ = Mock(return_value=False)

    def _run_code(*args, **kwargs):
        (source / "changed.py").write_text("x = 1\n", encoding="utf-8")
        return code_output, "sha256:" + ("c" * 64)

    def _run_stage(claim_arg, stage_arg, mode: str, payload: str):
        if mode == "test" and fail_test_timeout:
            exc = RuntimeExecutionError("test container timed out after 30s")
            setattr(exc, "container_timed_out", True)
            setattr(exc, "container_returncode", 124)
            raise exc
        return b""

    engine.run_code.side_effect = _run_code
    engine.run_stage.side_effect = _run_stage

    workspace = Mock()
    workspace.prepare_stage.return_value = (
        stage,
        {
            "repository": "org/repo",
            "branch": "codex/sh-06-4",
            "base_sha": "0" * 40,
            "handoff_path": ".handoff/SH-06-4.md",
            "write_paths": [
                "src/agent_workflow/application/runtime",
                ".handoff/SH-06-4.md",
            ],
        },
    )
    workspace.source.return_value = source
    workspace.source_digest.side_effect = lambda _src: next(digests)
    workspace.validated_result.return_value = SimpleNamespace(
        head_sha="f" * 40,
        pr_url="https://github.com/org/repo/pull/42",
    )

    registry = Mock()
    registry.plan.return_value = RuntimePlan(
        ("python", "-m", "agent_workflow.workers.agent_runtime")
    )
    registry.approved_image_id.return_value = "sha256:" + ("c" * 64)
    registry.result.side_effect = lambda req, out, observed_image_id=None: WorkerResult(
        request=req,
        declared_runtime_version="1.5.28",
        observed_image_id=observed_image_id,
        exit_code=0,
    )

    handoff = Mock()
    handoff_provider = Mock()
    handoff_provider.return_value.__enter__ = Mock(return_value=handoff)
    handoff_provider.return_value.__exit__ = Mock(return_value=False)

    service = AgentExecutionService(
        adapter_factory=lambda _guard: RuntimeAdapters(
            engine=engine, workspace=workspace
        ),
        runtime_spec=lambda: spec,
        registry=registry,
        assignment_payload=lambda _details: {
            "task_id": "SH-06-4",
            "repository": "org/repo",
            "branch": "codex/sh-06-4",
            "base_sha": "0" * 40,
            "context_paths": ["tests/test_sample.py"],
            "allowed_write_paths": [
                "src/agent_workflow/application/runtime",
                ".handoff/SH-06-4.md",
            ],
            "description": SECRET_PROMPT,
        },
        dispatch=Mock(),
        handoff_provider=handoff_provider,
        require_ci_tracking=False,
    )
    return service


def test_agent_execution_emits_phase_started_and_completed_without_secrets(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    claim = _claim()
    assignment = _assignment(claim)
    service = _build_service(tmp_path)

    with caplog.at_level(
        logging.INFO,
        logger="agent_workflow.application.runtime.services.agent_execution",
    ):
        execution = service.execute(claim, assignment, lambda: None)

    assert execution.head_sha == "f" * 40
    phase_records = [
        rec
        for rec in caplog.records
        if getattr(rec, "event", None) in {"phase_started", "phase_completed"}
    ]
    events_by_phase = [
        (getattr(rec, "phase", None), getattr(rec, "event", None))
        for rec in phase_records
    ]
    assert events_by_phase == [
        ("prepare", "phase_started"),
        ("prepare", "phase_completed"),
        ("code", "phase_started"),
        ("code", "phase_completed"),
        ("test", "phase_started"),
        ("test", "phase_completed"),
        ("publish", "phase_started"),
        ("publish", "phase_completed"),
    ]

    code_done = next(
        rec
        for rec in phase_records
        if rec.phase == "code" and rec.event == "phase_completed"
    )
    assert code_done.task_id == "SH-06-4"
    assert code_done.dispatch_id == claim.dispatch_id
    assert code_done.round == 1
    assert code_done.runtime == "agy"
    assert code_done.model == "gemini-4-hydrogen-medium"
    assert code_done.effort == "medium"
    assert code_done.outcome == "success"
    assert isinstance(code_done.duration_ms, float)
    assert code_done.prompt_chars > 0
    assert code_done.files_changed_count == 1
    assert code_done.diff_chars > 0

    formatter = JsonlFormatter(service="controller")
    for rec in phase_records:
        line = formatter.format(rec)
        assert "SUPER_SECRET_PROMPT_CANARY" not in line
        assert "ghp_SecretCanary123456" not in line
        parsed = json.loads(line)
        assert parsed["event"] in {"phase_started", "phase_completed"}
        assert parsed["task_id"] == "SH-06-4"
        assert parsed["phase"] in {"prepare", "code", "test", "publish"}
        assert parsed["round"] == 1
        assert parsed["runtime"] == "agy"
        if parsed["event"] == "phase_completed":
            assert isinstance(parsed["duration_ms"], (int, float))


def test_agent_execution_classifies_timeout_outcome(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    claim = _claim()
    assignment = _assignment(claim)
    service = _build_service(tmp_path, fail_test_timeout=True)

    with caplog.at_level(
        logging.INFO,
        logger="agent_workflow.application.runtime.services.agent_execution",
    ):
        with pytest.raises(RuntimeExecutionError):
            service.execute(claim, assignment, lambda: None)

    test_done = next(
        rec
        for rec in caplog.records
        if getattr(rec, "event", None) == "phase_completed"
        and getattr(rec, "phase", None) == "test"
    )
    assert test_done.outcome == "timeout"


def test_docker_reviewer_emits_review_phase_telemetry_and_usage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    bundle_path = tmp_path / "review_bundle.json"
    bundle_path.write_text(
        json.dumps(
            {
                "task": {"task_id": "SH-06-4"},
                "deterministic_checks": {"changed_files": ["a.py", "b.py"]},
                "diff": {"content": "+hello\n+world\n"},
            }
        ),
        encoding="utf-8",
    )
    verdict_json = json.dumps(
        {
            "verdict": "APPROVED",
            "summary": "LGTM",
            "findings": [],
            "prior_resolutions": {},
            "blocking_count": 0,
            "reviewed_head_sha": "c" * 40,
        }
    )

    def _fake_runner(*args, **kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout=verdict_json,
            stderr='WFC_TELEMETRY:{"input_tokens":800,"output_tokens":120,"total_tokens":920,"tool_error_count":0}\n',
        )

    executor = EphemeralDockerReviewExecutor(
        agents=(
            AgentSettings(
                id="agy-review",
                runtime="agy",
                provider="google",
                model="gemini-4-neon-medium",
                effort="medium",
                image="sha256:" + ("d" * 64),
                credential="cred-agy",
            ),
        ),
        credentials=(
            CredentialSettings(
                id="cred-agy",
                kind="agent-auth",
                env="AGY_API_KEY",
                purpose="reviewer",
            ),
        ),
        runner=_fake_runner,
    )
    # Stub volume inspection so no real docker CLI is invoked.
    executor._inspect_volume = lambda *a, **kw: "ok"  # type: ignore[method-assign]
    executor.build_docker_command = lambda *a, **kw: ["docker", "run", "dummy"]  # type: ignore[method-assign]

    req = ReviewExecutionRequest(
        attempt_id="attempt-1",
        task_id="SH-06-4",
        reviewed_head_sha="c" * 40,
        review_round=2,
        bundle_path=bundle_path,
        runtime_spec=RuntimeSpec("agy", "google", "gemini-4-neon-medium", "medium"),
    )

    with caplog.at_level(
        logging.INFO,
        logger="agent_workflow.infrastructure.review.docker_reviewer",
    ):
        payload = executor.execute(req)

    assert payload.verdict == "APPROVED"
    started_rec = next(
        rec for rec in caplog.records if getattr(rec, "event", None) == "phase_started"
    )
    done_rec = next(
        rec
        for rec in caplog.records
        if getattr(rec, "event", None) == "phase_completed"
    )
    assert started_rec.phase == "review"
    assert started_rec.round == 2
    assert done_rec.outcome == "success"
    assert done_rec.bundle_chars == len(bundle_path.read_text(encoding="utf-8"))
    assert done_rec.diff_chars == len("+hello\n+world\n")
    assert done_rec.files_changed_count == 2
    assert done_rec.input_tokens == 800
    assert done_rec.output_tokens == 120
    assert done_rec.total_tokens == 920
    assert done_rec.tool_error_count == 0


def test_docker_reviewer_emits_timeout_outcome_on_timeout_expired(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    bundle_path = tmp_path / "review_bundle.json"
    bundle_path.write_text("{}", encoding="utf-8")

    def _timeout_runner(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=["docker"], timeout=10, stderr="")

    executor = EphemeralDockerReviewExecutor(
        agents=(
            AgentSettings(
                id="agy-review",
                runtime="agy",
                provider="google",
                model="gemini-4-neon-medium",
                effort="medium",
                image="sha256:" + ("d" * 64),
                credential="cred-agy",
            ),
        ),
        credentials=(
            CredentialSettings(
                id="cred-agy",
                kind="agent-auth",
                env="AGY_API_KEY",
                purpose="reviewer",
            ),
        ),
        runner=_timeout_runner,
    )
    executor.build_docker_command = lambda *a, **kw: ["docker", "run", "dummy"]  # type: ignore[method-assign]

    req = ReviewExecutionRequest(
        attempt_id="attempt-2",
        task_id="SH-06-4",
        reviewed_head_sha="c" * 40,
        review_round=1,
        bundle_path=bundle_path,
        runtime_spec=RuntimeSpec("agy", "google", "gemini-4-neon-medium", "medium"),
    )

    with caplog.at_level(
        logging.INFO,
        logger="agent_workflow.infrastructure.review.docker_reviewer",
    ):
        with pytest.raises(RuntimeContractError):
            executor.execute(req)

    done_rec = next(
        rec
        for rec in caplog.records
        if getattr(rec, "event", None) == "phase_completed"
    )
    assert done_rec.phase == "review"
    assert done_rec.outcome == "timeout"


def test_grafana_dashboard_contains_logql_unwrap_telemetry_panels() -> None:
    dashboard_path = Path(
        "ops/observability/grafana/dashboards/agent-workflow-overview.json"
    )
    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
    panels = dashboard["panels"]
    panel_ids = [panel["id"] for panel in panels]
    assert len(panel_ids) == len(set(panel_ids))

    exprs = [
        target["expr"]
        for panel in panels
        for target in panel.get("targets", [])
        if isinstance(target.get("expr"), str)
    ]
    joined = "\n".join(exprs)
    assert "| unwrap duration_ms" in joined
    assert "| unwrap total_tokens" in joined
    assert "| unwrap prompt_chars" in joined
    assert "| unwrap tool_error_count" in joined
    assert "quantile_over_time(0.95" in joined


def test_worker_cli_code_emits_telemetry_without_breaking_wire_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = AgentSpec("agy", "google", "gemini-4-hydrogen-medium", "medium")
    req = ExecuteAgentRequest(
        version=WIRE_VERSION,
        dispatch_id="a" * 32,
        input_sha="b" * 40,
        spec=spec,
        role="dev",
        prompt="implement feature",
        deadline=9_999_999_999.0,
    )

    class _FakeCodeExecutor:
        def __init__(self) -> None:
            self.last_usage = CliUsageMetrics(
                input_tokens=320,
                output_tokens=85,
                cached_tokens=40,
                total_tokens=405,
                turns_count=3,
                tool_calls_count=7,
                tool_error_count=1,
            )

        def execute(self, request: ExecuteAgentRequest) -> ExecuteAgentResponse:
            return ExecuteAgentResponse(
                version=2,
                dispatch_id=request.dispatch_id,
                input_sha=request.input_sha,
                spec=request.spec,
                declared_runtime_version="1.5.28",
                exit_code=0,
                telemetry={"tokens": 405, "turns": 3, "tool_calls": 7},
            )

    monkeypatch.setattr(
        worker_cli,
        "get_code_executor_factory",
        lambda _runtime: _FakeCodeExecutor,
    )
    stdin = io.StringIO(encode_request(req))
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = worker_cli._run_code(
        runtime_name="agy",
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        workspace=tmp_path,
    )

    assert exit_code == 0
    decoded = decode_response(stdout.getvalue().strip())
    assert decoded.dispatch_id == req.dispatch_id
    assert stderr.getvalue() == ""
    combined = (stdout.getvalue() + stderr.getvalue()).encode("utf-8")
    runtime_req = RuntimeRequest(
        dispatch_id=req.dispatch_id,
        input_sha=req.input_sha,
        spec=RuntimeSpec("agy", "google", "gemini-4-hydrogen-medium", "medium"),
        role="dev",
        phase="code",
    )
    result = validate_worker_receipt(runtime_req, combined, "1.5.28", "Agy")
    assert result.exit_code == 0
    assert decoded.telemetry == {"tokens": 405, "turns": 3, "tool_calls": 7}

    with pytest.raises(RuntimeContractError):
        validate_worker_receipt(
            runtime_req,
            stdout.getvalue().encode("utf-8") + b"unexpected trailing text\n",
            "1.5.28",
            "Agy",
        )


def test_agent_execution_logs_code_usage_metrics_from_worker_output(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    claim = _claim()
    assignment = _assignment(claim)
    telemetry_bytes = (
        b"{}\n"
        b'WFC_TELEMETRY:{"input_tokens":500,"output_tokens":150,"cached_tokens":100,'
        b'"total_tokens":650,"turns_count":4,"tool_calls_count":9,"tool_error_count":2}\n'
    )
    service = _build_service(tmp_path, code_output=telemetry_bytes)

    with caplog.at_level(
        logging.INFO,
        logger="agent_workflow.application.runtime.services.agent_execution",
    ):
        service.execute(claim, assignment, lambda: None)

    code_done = next(
        rec
        for rec in caplog.records
        if getattr(rec, "event", None) == "phase_completed"
        and getattr(rec, "phase", None) == "code"
    )
    assert code_done.outcome == "success"
    assert code_done.input_tokens == 500
    assert code_done.output_tokens == 150
    assert code_done.cached_tokens == 100
    assert code_done.total_tokens == 650
    assert code_done.turns_count == 4
    assert code_done.tool_calls_count == 9
    assert code_done.tool_error_count == 2


def test_docker_reviewer_emits_failed_outcome_when_verdict_schema_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    bundle_path = tmp_path / "review_bundle.json"
    bundle_path.write_text("{}", encoding="utf-8")

    def _invalid_verdict_runner(*args, **kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"verdict": "NOT_A_VALID_VERDICT"}),
            stderr='WFC_TELEMETRY:{"input_tokens":110,"output_tokens":20,"total_tokens":130}\n',
        )

    executor = EphemeralDockerReviewExecutor(
        agents=(
            AgentSettings(
                id="agy-review",
                runtime="agy",
                provider="google",
                model="gemini-4-neon-medium",
                effort="medium",
                image="sha256:" + ("d" * 64),
                credential="cred-agy",
            ),
        ),
        credentials=(
            CredentialSettings(
                id="cred-agy",
                kind="agent-auth",
                env="AGY_API_KEY",
                purpose="reviewer",
            ),
        ),
        runner=_invalid_verdict_runner,
    )
    executor._inspect_volume = lambda *a, **kw: "ok"  # type: ignore[method-assign]
    executor.build_docker_command = lambda *a, **kw: ["docker", "run", "dummy"]  # type: ignore[method-assign]
    monkeypatch.setattr(
        ReviewVerdictPayload,
        "from_mapping",
        staticmethod(lambda _raw: (_ for _ in ()).throw(ValueError("invalid schema"))),
    )

    req = ReviewExecutionRequest(
        attempt_id="attempt-3",
        task_id="SH-06-4",
        reviewed_head_sha="c" * 40,
        review_round=1,
        bundle_path=bundle_path,
        runtime_spec=RuntimeSpec("agy", "google", "gemini-4-neon-medium", "medium"),
    )

    with caplog.at_level(
        logging.INFO,
        logger="agent_workflow.infrastructure.review.docker_reviewer",
    ):
        with pytest.raises(ValueError, match="invalid schema"):
            executor.execute(req)

    completed_records = [
        rec
        for rec in caplog.records
        if getattr(rec, "event", None) == "phase_completed"
    ]
    assert len(completed_records) == 1
    assert completed_records[0].outcome == "failed"
    assert completed_records[0].input_tokens == 110
    assert completed_records[0].output_tokens == 20
    assert completed_records[0].total_tokens == 130


def test_agent_execution_emits_prepare_and_publish_substep_telemetry(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    claim = _claim()
    assignment = _assignment(claim)
    stage_dir = tmp_path / "stage2"
    (stage_dir / "source" / "tests").mkdir(parents=True)
    (stage_dir / "source" / "file.py").write_text("x = 1\n", encoding="utf-8")
    (stage_dir / "source" / "tests" / "test_sample.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )

    engine = Mock()
    engine.require_leadership.return_value = None
    engine.assert_engine = Mock(return_value=None)
    engine.run_code.return_value = (b"ok", "sha256:" + ("c" * 64))
    engine.bind_engine.return_value.__enter__ = Mock(return_value=None)
    engine.bind_engine.return_value.__exit__ = Mock(return_value=False)

    def _run_stage(_claim, _stage, mode: str, _payload: str = "") -> bytes:
        if mode == "prepare":
            return (
                b'WFC_STAGE_TIMINGS: {"phase": "prepare", "cache_hit": true, '
                b'"substeps": {"fetch_ms": 15.0, "snapshot_ms": 5.0}}\n'
            )
        if mode == "publish":
            return (
                b'WFC_STAGE_TIMINGS: {"phase": "publish", '
                b'"substeps": {"commit_ms": 8.0, "push_ms": 22.0, "pr_ms": 14.0}}\n'
            )
        if mode == "code":
            (stage_dir / "source" / "file.py").write_text("x = 2\n", encoding="utf-8")
            return b"ok"
        return b"ok"

    engine.run_stage.side_effect = _run_stage

    workspace = Mock()
    workspace.prepare_stage.return_value = (
        stage_dir,
        {
            "task_id": "SH-06-4",
            "handoff_path": ".handoff/SH-06-4.md",
            "write_paths": [
                "src/agent_workflow/application/runtime",
                ".handoff/SH-06-4.md",
            ],
        },
    )
    workspace.source.return_value = stage_dir / "source"
    workspace.source_digest.side_effect = ["d" * 64, "e" * 64, "e" * 64]
    workspace.validated_result.return_value = Mock(
        head_sha="f" * 40, pr_url="https://github.com/org/repo/pull/1"
    )

    spec = RuntimeSpec(
        runtime="agy",
        provider="google",
        model="gemini-4-hydrogen-medium",
        effort="medium",
    )
    registry = Mock()
    registry.plan.return_value = RuntimePlan(
        ("python", "-m", "agent_workflow.workers.agent_runtime")
    )
    registry.approved_image_id.return_value = "sha256:" + ("c" * 64)
    registry.result.side_effect = lambda req, out, observed_image_id=None: WorkerResult(
        request=req,
        declared_runtime_version="1.5.28",
        observed_image_id=observed_image_id,
        exit_code=0,
    )
    handoff = Mock()
    handoff_provider = Mock()
    handoff_provider.return_value.__enter__ = Mock(return_value=handoff)
    handoff_provider.return_value.__exit__ = Mock(return_value=False)

    custom_service = AgentExecutionService(
        adapter_factory=lambda _guard: RuntimeAdapters(
            engine=engine, workspace=workspace
        ),
        runtime_spec=lambda: spec,
        registry=registry,
        assignment_payload=lambda _details: {
            "task_id": "SH-06-4",
            "repository": "org/repo",
            "branch": "codex/sh-06-4",
            "base_sha": "0" * 40,
            "context_paths": ["tests/test_sample.py"],
            "allowed_write_paths": [
                "src/agent_workflow/application/runtime",
                ".handoff/SH-06-4.md",
            ],
            "description": "implement",
        },
        dispatch=Mock(),
        handoff_provider=handoff_provider,
        require_ci_tracking=False,
    )

    with caplog.at_level(
        logging.INFO,
        logger="agent_workflow.application.runtime.services.agent_execution",
    ):
        custom_service.execute(claim, assignment, lambda: None)

    substep_records = [
        rec for rec in caplog.records if getattr(rec, "event", None) == "phase_substep"
    ]
    assert [(r.phase, r.substep, r.duration_ms) for r in substep_records] == [
        ("prepare", "fetch", 15.0),
        ("prepare", "snapshot", 5.0),
        ("publish", "commit", 8.0),
        ("publish", "push", 22.0),
        ("publish", "pr", 14.0),
    ]
    assert substep_records[0].cache_hit is True
