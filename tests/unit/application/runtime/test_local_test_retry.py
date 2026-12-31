from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.dispatch.run_dispatch_pass import RunDispatchPassUseCase
from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.dtos import (
    RuntimePlan,
    RuntimeSpec,
)
from agent_workflow.application.runtime.ports import IRuntimeEngine
from agent_workflow.application.runtime.services.agent_execution import (
    AgentExecutionService,
)
from agent_workflow.application.runtime.services.test_retry import (
    DEFAULT_MAX_FAILURE_SUMMARY_CHARS,
    extract_failed_test_node_ids,
    is_repeated_failing_node_set,
    sanitize_test_failure_summary,
)
from agent_workflow.application.runtime.services.test_retry import (
    test_failure_fingerprint as compute_failure_fingerprint,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus

TASK_ID = "SH-04E-7"
DISPATCH_ID = "a" * 32
INPUT_SHA = "b" * 40
HEAD_SHA = "c" * 40
IDENTITY = DispatchIdentity(1, 2, "agent-bot", 3)
CLAIM = DispatchClaim(
    DISPATCH_ID,
    TASK_ID,
    INPUT_SHA,
    9_999_999_999.0,
    0,
    identity=IDENTITY,
)

TASK = ReviewTask(
    task_id=TASK_ID,
    repository="builacviet/agent-workflow",
    branch="codex/sh-04e-7",
    base_sha=INPUT_SHA,
    current_head_sha=None,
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
DETAILS = CoderAssignmentOutput(
    GetReviewContextOutput(TASK, 1, 2, None, None, (), ()), ()
)
CONTEXT = {
    "task_id": TASK_ID,
    "repository": TASK.repository,
    "branch": TASK.branch,
    "base_sha": INPUT_SHA,
    "current_head_sha": None,
    "status": WorkflowStatus.READY,
    "completed_review_rounds": 0,
    "allowed_write_paths": [
        "src/agent_workflow/application/runtime",
        "tests/unit/application/runtime",
    ],
    "context_paths": [],
    "handoff_path": f".handoff/{TASK_ID}.md",
}
ASSIGNMENT = {
    "task_id": TASK_ID,
    "status": WorkflowStatus.READY,
    "completed_review_rounds": 0,
    "base_sha": INPUT_SHA,
    "current_head_sha": None,
    "details": DETAILS,
}


def _make_test_failure(
    *,
    returncode: int | None = 1,
    excerpt: str = "FAILED tests/unit/test_sample.py::test_ok - AssertionError: 1 != 2",
    duration_ms: float = 123.4,
    timed_out: bool = False,
    message: str | None = None,
) -> RuntimeExecutionError:
    exc = RuntimeExecutionError(
        message or f"coder/test container failed (exit {returncode})"
    )
    setattr(exc, "container_returncode", returncode)
    setattr(exc, "container_duration_ms", duration_ms)
    setattr(exc, "container_output_excerpt", excerpt)
    setattr(exc, "container_stderr_tail", excerpt)
    setattr(exc, "container_timed_out", timed_out)
    return exc


def _build_harness(test_outcomes: list[object]):
    code_prompts: list[str] = []
    stages_run: list[str] = []
    digest_counter = {"n": 0}
    outcomes = list(test_outcomes)

    engine = Mock(spec=IRuntimeEngine)
    engine.require_leadership.return_value = None
    engine.validate_image.return_value = None
    engine.assert_engine.return_value = None
    engine.stop.return_value = None
    engine.release_engine.return_value = None

    @contextmanager
    def _bind_engine(_dispatch_id: str):
        yield

    engine.bind_engine.side_effect = _bind_engine

    def _run_code(claim, source, plan, request, prompt, approved_image_id):
        stages_run.append("code")
        code_prompts.append(prompt)
        return b"{}", "sha256:" + "d" * 64

    engine.run_code.side_effect = _run_code

    def _run_stage(claim, stage_or_source, mode, payload=""):
        stages_run.append(mode)
        if mode == "test":
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        return b"{}"

    engine.run_stage.side_effect = _run_stage

    workspace = Mock()
    stage_path = Path("/tmp/stage")
    source_path = Path("/tmp/stage/source")
    envelope = {
        "write_paths": list(CONTEXT["allowed_write_paths"]),
        "handoff_path": CONTEXT["handoff_path"],
    }
    workspace.prepare_stage.return_value = (stage_path, envelope)
    workspace.source.return_value = source_path

    def _source_digest(_source):
        digest_counter["n"] += 1
        return f"digest-{digest_counter['n']}"

    workspace.source_digest.side_effect = _source_digest
    workspace.check_source_digest.return_value = None
    workspace.validated_result.return_value = SimpleNamespace(
        head_sha=HEAD_SHA,
        pr_url="https://github.com/builacviet/agent-workflow/pull/42",
    )

    adapters = SimpleNamespace(engine=engine, workspace=workspace)
    registry = Mock()
    registry.plan.return_value = RuntimePlan(command=("codex",), env=())
    registry.approved_image_id.return_value = "sha256:" + "d" * 64
    registry.result.return_value = SimpleNamespace(
        declared_runtime_version="1.0.0",
        observed_image_id="sha256:" + "d" * 64,
        telemetry="{}",
    )
    dispatch = Mock()
    handoff = Mock()
    handoff_cm = Mock()
    handoff_cm.__enter__ = Mock(return_value=handoff)
    handoff_cm.__exit__ = Mock(return_value=False)
    ci = Mock()

    service = AgentExecutionService(
        adapter_factory=lambda _guard: adapters,
        runtime_spec=lambda: RuntimeSpec(
            runtime="codex", provider="openai", model="gpt-5", effort="medium"
        ),
        registry=registry,
        assignment_payload=lambda _details: dict(CONTEXT),
        dispatch=dispatch,
        handoff_provider=lambda: handoff_cm,
        require_ci_tracking=True,
        ci=ci,
    )
    return service, stages_run, code_prompts, dispatch, handoff, ci


def test_pass_on_first_run_does_not_retry(caplog):
    caplog.set_level(logging.INFO)
    service, stages_run, code_prompts, _dispatch, handoff, ci = _build_harness([b"ok"])

    result = service.execute(CLAIM, ASSIGNMENT, lambda: None)

    assert result.head_sha == HEAD_SHA
    assert stages_run == ["prepare", "code", "test", "publish"]
    assert len(code_prompts) == 1
    handoff.execute.assert_called_once()
    ci.execute.assert_called_once_with(TASK_ID, 42, HEAD_SHA)
    assert not any(
        getattr(rec, "event", None) == "local_test_retry" for rec in caplog.records
    )


def test_fail_once_then_coder_fixes_and_passes_continues_to_publish(caplog):
    caplog.set_level(logging.INFO)
    failure = _make_test_failure(
        returncode=2,
        excerpt="FAILED tests/unit/application/runtime/test_x.py::test_a - AssertionError: expected 1",
        duration_ms=250.5,
    )
    service, stages_run, code_prompts, _dispatch, handoff, ci = _build_harness(
        [failure, b"ok", b"ok"]
    )

    result = service.execute(CLAIM, ASSIGNMENT, lambda: None)

    assert result.head_sha == HEAD_SHA
    assert stages_run == ["prepare", "code", "test", "code", "test", "test", "publish"]
    assert len(code_prompts) == 2
    retry_prompt = code_prompts[1]
    assert "[LOCAL TEST FAILURE - RETRY ROUND 1/4]" in retry_prompt
    assert "exit code 2" in retry_prompt
    assert "FAILED tests/unit/application/runtime/test_x.py::test_a" in retry_prompt
    assert "allowed_write_paths" in retry_prompt
    handoff.execute.assert_called_once()
    ci.execute.assert_called_once()

    retry_records = [
        rec
        for rec in caplog.records
        if getattr(rec, "event", None) == "local_test_retry"
    ]
    assert len(retry_records) == 1
    rec = retry_records[0]
    assert rec.phase == "test"
    assert rec.task_id == TASK_ID
    assert rec.dispatch_id == DISPATCH_ID
    assert rec.retry_round == 1
    assert rec.returncode == 2
    assert rec.duration_ms == 250.5

    passed_records = [
        rec
        for rec in caplog.records
        if getattr(rec, "event", None) == "local_test_retry_passed"
    ]
    assert len(passed_records) == 1
    assert passed_records[0].retry_round == 1
    assert passed_records[0].returncode == 0


def test_fail_five_times_exhausts_retries_and_blocks_pre_publish_releasing_slot(
    caplog,
):
    caplog.set_level(logging.INFO)
    failures = [
        _make_test_failure(returncode=1, excerpt="FAILED test_one", duration_ms=101.0),
        _make_test_failure(returncode=1, excerpt="FAILED test_two", duration_ms=102.0),
        _make_test_failure(
            returncode=1, excerpt="FAILED test_three", duration_ms=103.0
        ),
        _make_test_failure(returncode=1, excerpt="FAILED test_four", duration_ms=104.0),
        _make_test_failure(returncode=1, excerpt="FAILED test_five", duration_ms=105.0),
    ]
    service, stages_run, code_prompts, _dispatch, handoff, ci = _build_harness(failures)

    leadership = Mock()
    leadership.try_acquire.return_value = True
    leadership.is_held.return_value = True
    dispatch_repo = Mock()
    dispatch_repo.claim.return_value = CLAIM
    assignment_reader = Mock()
    assignment_reader.get_coder_assignment.return_value = dict(ASSIGNMENT)

    use_case = RunDispatchPassUseCase(
        leadership,
        dispatch_repo,
        assignment_reader,
        service,
    )

    with pytest.raises(RuntimeExecutionError) as exc_info:
        use_case.execute({TASK_ID})

    assert stages_run == [
        "prepare",
        "code",
        "test",
        "code",
        "test",
        "code",
        "test",
        "code",
        "test",
        "code",
        "test",
    ]
    assert len(code_prompts) == 5
    handoff.execute.assert_not_called()
    ci.execute.assert_not_called()
    assert getattr(exc_info.value, "dispatch_stage", None) == "test"
    notice = getattr(exc_info.value, "dispatch_blocked_notice", None)
    assert notice is not None
    assert notice.status == "ESCALATED"
    assert notice.slot_released is True
    dispatch_repo.escalate_local_test_failure.assert_called_once()
    dispatch_repo.block.assert_not_called()

    retry_events = [
        (getattr(rec, "event", None), getattr(rec, "retry_round", None))
        for rec in caplog.records
        if str(getattr(rec, "event", "")).startswith("local_test_retry")
    ]
    assert retry_events == [
        ("local_test_retry", 1),
        ("local_test_retry", 2),
        ("local_test_retry", 3),
        ("local_test_retry", 4),
        ("local_test_retry_exhausted", 4),
    ]


@pytest.mark.parametrize(
    "infra_exc",
    [
        TimeoutError("test container timed out"),
        _make_test_failure(returncode=124, timed_out=True, excerpt="timed out"),
        _make_test_failure(returncode=None, timed_out=False, excerpt="docker error"),
        RuntimeContractError("worker image differs from approved pin"),
    ],
)
def test_infra_or_timeout_failure_fails_closed_without_retry(infra_exc):
    service, stages_run, code_prompts, _dispatch, handoff, _ci = _build_harness(
        [infra_exc]
    )

    with pytest.raises(type(infra_exc)):
        service.execute(CLAIM, ASSIGNMENT, lambda: None)

    assert stages_run == ["prepare", "code", "test"]
    assert len(code_prompts) == 1
    handoff.execute.assert_not_called()


def test_same_error_on_retry_fails_closed_early(caplog):
    caplog.set_level(logging.INFO)
    err1 = _make_test_failure(
        returncode=1,
        excerpt="FAILED tests/unit/test_a.py::test_x - AssertionError: boom\n1 failed in 0.12s\nobj at 0x7f1234",
        duration_ms=120.0,
    )
    err2 = _make_test_failure(
        returncode=1,
        excerpt="FAILED tests/unit/test_a.py::test_x - AssertionError: boom\n1 failed in 0.99s\nobj at 0x7f9999",
        duration_ms=990.0,
    )
    service, stages_run, code_prompts, _dispatch, _handoff, _ci = _build_harness(
        [err1, err2]
    )

    with pytest.raises(RuntimeExecutionError):
        service.execute(CLAIM, ASSIGNMENT, lambda: None)

    assert stages_run == ["prepare", "code", "test", "code", "test"]
    assert len(code_prompts) == 2
    assert any(
        getattr(rec, "event", None) == "local_test_retry_same_error"
        for rec in caplog.records
    )


def test_sanitize_test_failure_summary_redacts_secrets_env_and_dsn():
    raw = (
        "DATABASE_URL=postgresql://admin:supersecret@db.internal:5432/prod\n"
        "REDIS_URL=redis://:redispass@cache.internal:6379/0\n"
        "OPENAI_API_KEY=sk-testsecretvalue123456\n"
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig\n"
        "-----BEGIN RSA PRIVATE KEY-----\nabc123\n-----END RSA PRIVATE KEY-----\n"
        "FAILED tests/test_ok.py::test_fail - AssertionError: expected 1 got 2"
    )
    exc = _make_test_failure(returncode=1, excerpt=raw)
    summary = sanitize_test_failure_summary(exc, returncode=1)

    assert "supersecret" not in summary
    assert "redispass" not in summary
    assert "sk-testsecretvalue123456" not in summary
    assert "eyJhbGciOiJIUzI1NiJ9" not in summary
    assert "abc123" not in summary
    assert "db.internal" not in summary
    assert "FAILED tests/test_ok.py::test_fail" in summary

    fp1 = compute_failure_fingerprint(1, "1 failed in 0.11s at 0xabc1")
    fp2 = compute_failure_fingerprint(1, "1 failed in 2.34s at 0xdef9")
    assert fp1 == fp2


def test_sanitize_test_failure_summary_preserves_full_short_summary_and_redacts_secrets():
    assert DEFAULT_MAX_FAILURE_SUMMARY_CHARS == 16000
    failure_count = 14
    noise_blocks = "\n".join(
        f"____ test_case_{idx:02d} ____\n"
        f"DATABASE_URL=postgresql://admin:topsecret{idx}@db.internal:5432/prod\n"
        f"OPENAI_API_KEY=sk-secretkeyvalue{idx:04d}abcdef\n"
        f"detail: {'z' * 500}\n"
        for idx in range(1, failure_count + 1)
    )
    summary_lines = "\n".join(
        f"FAILED tests/unit/test_suite.py::test_case_{idx:02d} - AssertionError: mismatch"
        for idx in range(1, failure_count + 1)
    )
    raw = (
        f"{noise_blocks}"
        "=========================== short test summary info ===========================\n"
        f"{summary_lines}\n"
        f"======================== {failure_count} failed in 2.34s ========================\n"
    )
    exc = _make_test_failure(returncode=1, excerpt=raw)
    summary = sanitize_test_failure_summary(exc, returncode=1, max_chars=1800)

    assert len(summary) <= 1800
    assert summary.startswith("...[truncated]\n")
    assert "short test summary info" in summary
    for idx in range(1, failure_count + 1):
        assert f"FAILED tests/unit/test_suite.py::test_case_{idx:02d}" in summary
        assert f"topsecret{idx}" not in summary
        assert f"sk-secretkeyvalue{idx:04d}abcdef" not in summary

    # When the short test summary info block alone exceeds max_chars, keep it intact.
    tiny = sanitize_test_failure_summary(exc, returncode=1, max_chars=300)
    assert "short test summary info" in tiny
    for idx in range(1, failure_count + 1):
        assert f"FAILED tests/unit/test_suite.py::test_case_{idx:02d}" in tiny
        assert f"topsecret{idx}" not in tiny


def test_default_failure_summary_budget_retains_long_multi_failure_context():
    summary_block = (
        "================ short test summary info ================\n"
        + "\n".join(
            f"FAILED tests/unit/test_suite.py::test_case_{idx:02d} - AssertionError"
            for idx in range(40)
        )
    )
    raw = ("traceback context " + "x" * 7000 + "\n") + summary_block
    exc = _make_test_failure(returncode=1, excerpt=raw)

    summary = sanitize_test_failure_summary(exc, returncode=1)

    assert len(summary) > 6000
    assert len(summary) <= 16000
    assert "traceback context" in summary
    assert "FAILED tests/unit/test_suite.py::test_case_39" in summary


def test_invalid_max_test_retries_rejected():
    with pytest.raises(InvalidApplicationRequestError, match="max_test_retries"):
        AgentExecutionService(
            adapter_factory=lambda _g: Mock(),
            runtime_spec=lambda: Mock(),
            registry=Mock(plan=Mock(), approved_image_id=Mock(), result=Mock()),
            assignment_payload=lambda _d: {},
            dispatch=Mock(record_runtime_evidence=Mock()),
            handoff_provider=lambda: Mock(),
            require_ci_tracking=False,
            max_test_retries=-1,
        )


def test_sanitize_test_failure_summary_strips_warnings_and_pytest_pluggy_frames():
    raw = (
        "tests/unit/test_math.py:12: in test_add\n"
        "    assert add(1, 2) == 4\n"
        "E   AssertionError: assert 3 == 4\n"
        "E   - 4\n"
        "E   + 3\n"
        "/usr/local/lib/python3.12/site-packages/_pytest/runner.py:341: in from_call\n"
        "    result = func()\n"
        "/usr/local/lib/python3.12/site-packages/pluggy/_callers.py:103: in _multicall\n"
        "    res = hook_impl.function(*args)\n"
        "=============================== warnings summary ===============================\n"
        "tests/unit/test_math.py::test_add\n"
        "  /usr/local/lib/python3.12/site-packages/pydantic/main.py:10: DeprecationWarning: old api\n"
        "-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html\n"
        "=========================== short test summary info ============================\n"
        "FAILED tests/unit/test_math.py::test_add - AssertionError: assert 3 == 4\n"
        "======================== 1 failed, 1 warning in 0.12s ==========================\n"
    )
    exc = _make_test_failure(returncode=1, excerpt=raw)
    summary = sanitize_test_failure_summary(exc, returncode=1)

    assert len(summary) <= DEFAULT_MAX_FAILURE_SUMMARY_CHARS
    assert "warnings summary" not in summary
    assert "DeprecationWarning" not in summary
    assert "-- Docs:" not in summary
    assert "/_pytest/" not in summary
    assert "/pluggy/" not in summary
    assert "result = func()" not in summary
    assert "res = hook_impl.function(*args)" not in summary
    assert "tests/unit/test_math.py:12: in test_add" in summary
    assert "E   AssertionError: assert 3 == 4" in summary
    assert "E   - 4" in summary
    assert "E   + 3" in summary
    assert "short test summary info" in summary
    assert (
        "FAILED tests/unit/test_math.py::test_add - AssertionError: assert 3 == 4"
        in summary
    )


def test_compact_retry_prompt_omits_brief_note_and_tracks_previous_attempt(
    tmp_path: Path,
):
    source = tmp_path / "source"
    (source / "src" / "agent_workflow").mkdir(parents=True)
    (source / "tests" / "unit").mkdir(parents=True)
    (source / "src" / "agent_workflow" / "mod.py").write_text(
        "VAL = 1\n", encoding="utf-8"
    )
    (source / "tests" / "unit" / "test_mod.py").write_text(
        "def test_a(): pass\n", encoding="utf-8"
    )
    stage = tmp_path / "stage"
    stage.mkdir()

    code_prompts: list[str] = []
    outcomes: list[object] = [
        _make_test_failure(
            returncode=1,
            excerpt=(
                "FAILED tests/unit/test_mod.py::test_a - AssertionError: first\n"
                "FAILED tests/unit/test_mod.py::test_b - AssertionError: b"
            ),
        ),
        _make_test_failure(
            returncode=1,
            excerpt=(
                "FAILED tests/unit/test_mod.py::test_a - AssertionError: second\n"
                "FAILED tests/unit/test_mod.py::test_c - AssertionError: c"
            ),
        ),
        b"ok",
        b"ok",
    ]
    digest_counter = {"n": 0}

    engine = Mock(spec=IRuntimeEngine)
    engine.require_leadership.return_value = None
    engine.validate_image.return_value = None
    engine.assert_engine.return_value = None
    engine.stop.return_value = None
    engine.release_engine.return_value = None

    @contextmanager
    def _bind_engine(_dispatch_id: str):
        yield

    engine.bind_engine.side_effect = _bind_engine

    def _run_code(claim, src, plan, request, prompt, approved_image_id):
        code_prompts.append(prompt)
        (src / "src" / "agent_workflow" / "mod.py").write_text(
            f"VAL = {len(code_prompts) + 1}\n", encoding="utf-8"
        )
        return b"{}", "sha256:" + "d" * 64

    engine.run_code.side_effect = _run_code

    def _run_stage(claim, stage_or_source, mode, payload=""):
        if mode == "test":
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        return b"{}"

    engine.run_stage.side_effect = _run_stage

    workspace = Mock()
    workspace.prepare_stage.return_value = (
        stage,
        {
            "write_paths": list(CONTEXT["allowed_write_paths"]),
            "handoff_path": CONTEXT["handoff_path"],
        },
    )
    workspace.source.return_value = source

    def _source_digest(_source):
        digest_counter["n"] += 1
        return f"digest-{digest_counter['n']}"

    workspace.source_digest.side_effect = _source_digest
    workspace.check_source_digest.return_value = None
    workspace.validated_result.return_value = SimpleNamespace(
        head_sha=HEAD_SHA,
        pr_url="https://github.com/builacviet/agent-workflow/pull/42",
    )

    compiler = Mock()
    compiler.compile_and_stage.return_value = (
        stage / "brief.json",
        SimpleNamespace(
            context_files=("src/agent_workflow/mod.py",),
            mapped_test_paths=("tests/unit/test_mod.py",),
            truncated=False,
        ),
    )

    handoff_cm = Mock()
    handoff_cm.__enter__ = Mock(return_value=Mock())
    handoff_cm.__exit__ = Mock(return_value=False)

    service = AgentExecutionService(
        adapter_factory=lambda _guard: SimpleNamespace(
            engine=engine, workspace=workspace
        ),
        runtime_spec=lambda: RuntimeSpec(
            runtime="codex", provider="openai", model="gpt-5", effort="medium"
        ),
        registry=Mock(
            plan=Mock(return_value=RuntimePlan(command=("codex",), env=())),
            approved_image_id=Mock(return_value="sha256:" + "d" * 64),
            result=Mock(
                return_value=SimpleNamespace(
                    declared_runtime_version="1.0.0",
                    observed_image_id="sha256:" + "d" * 64,
                    telemetry="{}",
                )
            ),
        ),
        assignment_payload=lambda _details: dict(CONTEXT),
        dispatch=Mock(),
        handoff_provider=lambda: handoff_cm,
        require_ci_tracking=False,
        context_compiler=compiler,
    )

    assert service.execute(CLAIM, ASSIGNMENT, lambda: None).head_sha == HEAD_SHA
    assert len(code_prompts) == 3

    # Initial prompt contains the pre-compiled AST brief_note.
    assert "Pre-compiled AST context:" in code_prompts[0]

    # Retry round 1 omits stale brief_note, keeps task contract and edited files.
    retry_1 = code_prompts[1]
    assert "Pre-compiled AST context:" not in retry_1
    assert f'"task_id": "{TASK_ID}"' in retry_1
    assert "[LOCAL TEST FAILURE - RETRY ROUND 1/4]" in retry_1
    assert "Previous attempt summary:" in retry_1
    assert "Edited files: src/agent_workflow/mod.py" in retry_1
    assert "Repeated failing tests: <none>" in retry_1

    # Retry round 2 omits brief_note and flags test_a as repeated failing test.
    retry_2 = code_prompts[2]
    assert "Pre-compiled AST context:" not in retry_2
    assert "[LOCAL TEST FAILURE - RETRY ROUND 2/4]" in retry_2
    assert "Edited files: src/agent_workflow/mod.py" in retry_2
    assert "Repeated failing tests: tests/unit/test_mod.py::test_a" in retry_2
    assert "tests/unit/test_mod.py::test_c" not in retry_2.split("Instructions:")[0]


def test_extract_failed_test_node_ids_validates_and_falls_back_to_paths():
    summary = (
        "FAILED tests/unit/test_a.py::test_one - AssertionError\n"
        "ERROR tests/unit/test_a.py::TestCls::test_two[p1-2.0]\n"
        "FAILED tests/../test_escape.py::test_bad\n"
        "FAILED tests/unit/test_b.py::test_bad;rm\n"
    )
    assert extract_failed_test_node_ids(summary=summary) == (
        "tests/unit/test_a.py::TestCls::test_two[p1-2.0]",
        "tests/unit/test_a.py::test_one",
    )

    # Collection error with file path only falls back safely to file path.
    exc_file_only = _make_test_failure(
        excerpt="ERROR tests/unit/test_collect.py\ntests/unit/test_collect.py:5: SyntaxError"
    )
    assert extract_failed_test_node_ids(exc_file_only) == (
        "tests/unit/test_collect.py",
    )

    # Unsafe node ID falls back safely to the validated file path only.
    exc_unsafe_node = _make_test_failure(
        excerpt="FAILED tests/unit/test_bad.py::test_x;rm -rf /\n"
    )
    assert extract_failed_test_node_ids(exc_unsafe_node) == ("tests/unit/test_bad.py",)

    assert is_repeated_failing_node_set(frozenset(), frozenset()) is False
    assert (
        is_repeated_failing_node_set(
            frozenset({"tests/unit/test_a.py::test_one"}),
            frozenset({"tests/unit/test_a.py::test_one"}),
        )
        is True
    )
    assert (
        is_repeated_failing_node_set(
            frozenset({"tests/unit/test_a.py::test_one"}),
            frozenset({"tests/unit/test_a.py::test_two"}),
        )
        is False
    )


def _build_two_stage_harness(
    tmp_path: Path,
    test_outcomes: list[object],
    *,
    max_test_retries: int = 4,
):
    import json as _json

    source = tmp_path / "source"
    (source / "src" / "agent_workflow").mkdir(parents=True, exist_ok=True)
    (source / "tests" / "unit" / "application" / "runtime").mkdir(
        parents=True, exist_ok=True
    )
    (source / "src" / "agent_workflow" / "mod.py").write_text(
        "VAL = 1\n", encoding="utf-8"
    )
    (source / "tests" / "unit" / "application" / "runtime" / "test_one.py").write_text(
        "def test_a(): pass\ndef test_b(): pass\n", encoding="utf-8"
    )
    (source / "tests" / "unit" / "application" / "runtime" / "test_two.py").write_text(
        "def test_c(): pass\n", encoding="utf-8"
    )
    stage = tmp_path / "stage"
    stage.mkdir(exist_ok=True)

    stages_run: list[str] = []
    test_payloads: list[list[str]] = []
    code_prompts: list[str] = []
    outcomes = list(test_outcomes)
    digest_counter = {"n": 0}

    engine = Mock(spec=IRuntimeEngine)
    engine.require_leadership.return_value = None
    engine.validate_image.return_value = None
    engine.assert_engine.return_value = None
    engine.stop.return_value = None
    engine.release_engine.return_value = None

    @contextmanager
    def _bind_engine(_dispatch_id: str):
        yield

    engine.bind_engine.side_effect = _bind_engine

    def _run_code(claim, src, plan, request, prompt, approved_image_id):
        stages_run.append("code")
        code_prompts.append(prompt)
        (src / "src" / "agent_workflow" / "mod.py").write_text(
            f"VAL = {len(code_prompts) + 1}\n", encoding="utf-8"
        )
        return b"{}", "sha256:" + "d" * 64

    engine.run_code.side_effect = _run_code

    def _run_stage(claim, stage_or_source, mode, payload=""):
        stages_run.append(mode)
        if mode == "test":
            test_payloads.append(_json.loads(payload)["targets"])
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        return b"{}"

    engine.run_stage.side_effect = _run_stage

    workspace = Mock()
    workspace.prepare_stage.return_value = (
        stage,
        {
            "write_paths": list(CONTEXT["allowed_write_paths"]),
            "handoff_path": CONTEXT["handoff_path"],
        },
    )
    workspace.source.return_value = source

    def _source_digest(_source):
        digest_counter["n"] += 1
        return f"digest-{digest_counter['n']}"

    workspace.source_digest.side_effect = _source_digest
    workspace.check_source_digest.return_value = None
    workspace.validated_result.return_value = SimpleNamespace(
        head_sha=HEAD_SHA,
        pr_url="https://github.com/builacviet/agent-workflow/pull/42",
    )

    compiler = Mock()
    compiler.compile_and_stage.return_value = (
        stage / "brief.json",
        SimpleNamespace(
            context_files=("src/agent_workflow/mod.py",),
            mapped_test_paths=(
                "tests/unit/application/runtime/test_one.py",
                "tests/unit/application/runtime/test_two.py",
            ),
            truncated=False,
        ),
    )

    handoff_cm = Mock()
    handoff_cm.__enter__ = Mock(return_value=Mock())
    handoff_cm.__exit__ = Mock(return_value=False)

    service = AgentExecutionService(
        adapter_factory=lambda _guard: SimpleNamespace(
            engine=engine, workspace=workspace
        ),
        runtime_spec=lambda: RuntimeSpec(
            runtime="codex", provider="openai", model="gpt-5", effort="medium"
        ),
        registry=Mock(
            plan=Mock(return_value=RuntimePlan(command=("codex",), env=())),
            approved_image_id=Mock(return_value="sha256:" + "d" * 64),
            result=Mock(
                return_value=SimpleNamespace(
                    declared_runtime_version="1.0.0",
                    observed_image_id="sha256:" + "d" * 64,
                    telemetry="{}",
                )
            ),
        ),
        assignment_payload=lambda _details: dict(CONTEXT),
        dispatch=Mock(),
        handoff_provider=lambda: handoff_cm,
        require_ci_tracking=False,
        context_compiler=compiler,
        max_test_retries=max_test_retries,
    )
    return service, stages_run, test_payloads, code_prompts


def test_two_stage_fast_retry_then_mandatory_full_confirm_pass(tmp_path: Path, caplog):
    caplog.set_level(logging.INFO)
    fail_node = _make_test_failure(
        returncode=1,
        excerpt="FAILED tests/unit/application/runtime/test_one.py::test_a - AssertionError: boom",
    )
    service, stages_run, test_payloads, _code_prompts = _build_two_stage_harness(
        tmp_path, [fail_node, b"ok", b"ok"]
    )

    result = service.execute(CLAIM, ASSIGNMENT, lambda: None)

    assert result.head_sha == HEAD_SHA
    assert stages_run == ["prepare", "code", "test", "code", "test", "test", "publish"]
    full_targets = [
        "tests/unit/application/runtime/test_one.py",
        "tests/unit/application/runtime/test_two.py",
    ]
    assert test_payloads == [
        full_targets,
        ["tests/unit/application/runtime/test_one.py::test_a"],
        full_targets,
    ]
    assert any(
        getattr(rec, "event", None) == "local_test_fast_retry_passed"
        for rec in caplog.records
    )
    assert any(
        getattr(rec, "event", None) == "local_test_retry_passed"
        for rec in caplog.records
    )


def test_confirm_pass_failure_reenters_retry_loop_and_respects_max_retries(
    tmp_path: Path,
):
    fail_initial = _make_test_failure(
        returncode=1,
        excerpt="FAILED tests/unit/application/runtime/test_one.py::test_a - AssertionError: a",
    )
    fail_confirm = _make_test_failure(
        returncode=1,
        excerpt="FAILED tests/unit/application/runtime/test_two.py::test_c - AssertionError: c",
    )
    # Initial full fails on test_a -> fast retry test_a passes -> confirm reveals test_c
    # -> fast retry test_c passes -> final full confirm passes -> publish
    service, stages_run, test_payloads, code_prompts = _build_two_stage_harness(
        tmp_path,
        [fail_initial, b"ok", fail_confirm, b"ok", b"ok"],
        max_test_retries=2,
    )

    result = service.execute(CLAIM, ASSIGNMENT, lambda: None)

    assert result.head_sha == HEAD_SHA
    assert len(code_prompts) == 3
    assert stages_run == [
        "prepare",
        "code",
        "test",  # initial full -> fail test_a
        "code",
        "test",  # fast retry test_a -> pass
        "test",  # confirm full -> fail test_c
        "code",
        "test",  # fast retry test_c -> pass
        "test",  # confirm full -> pass
        "publish",
    ]
    full_targets = [
        "tests/unit/application/runtime/test_one.py",
        "tests/unit/application/runtime/test_two.py",
    ]
    assert test_payloads == [
        full_targets,
        ["tests/unit/application/runtime/test_one.py::test_a"],
        full_targets,
        ["tests/unit/application/runtime/test_two.py::test_c"],
        full_targets,
    ]


def test_confirm_pass_failure_exhausts_max_retries_without_publish(tmp_path: Path):
    fail_initial = _make_test_failure(
        returncode=1,
        excerpt="FAILED tests/unit/application/runtime/test_one.py::test_a - AssertionError: a",
    )
    fail_confirm = _make_test_failure(
        returncode=1,
        excerpt="FAILED tests/unit/application/runtime/test_two.py::test_c - AssertionError: c",
    )
    service, stages_run, _test_payloads, _code_prompts = _build_two_stage_harness(
        tmp_path,
        [fail_initial, b"ok", fail_confirm],
        max_test_retries=1,
    )

    with pytest.raises(RuntimeExecutionError) as exc_info:
        service.execute(CLAIM, ASSIGNMENT, lambda: None)

    assert getattr(exc_info.value, "local_test_retry_exhausted", False) is True
    assert "publish" not in stages_run


def test_repeated_failing_node_set_stops_early_even_with_different_error_message(
    tmp_path: Path, caplog
):
    caplog.set_level(logging.INFO)
    err1 = _make_test_failure(
        returncode=1,
        excerpt="FAILED tests/unit/application/runtime/test_one.py::test_a - AssertionError: got 1",
    )
    err2 = _make_test_failure(
        returncode=1,
        excerpt="FAILED tests/unit/application/runtime/test_one.py::test_a - AssertionError: got 2",
    )
    service, stages_run, test_payloads, code_prompts = _build_two_stage_harness(
        tmp_path, [err1, err2], max_test_retries=4
    )

    with pytest.raises(RuntimeExecutionError):
        service.execute(CLAIM, ASSIGNMENT, lambda: None)

    assert stages_run == ["prepare", "code", "test", "code", "test"]
    assert len(code_prompts) == 2
    assert test_payloads[1] == ["tests/unit/application/runtime/test_one.py::test_a"]
    assert any(
        getattr(rec, "event", None) == "local_test_retry_same_nodes"
        for rec in caplog.records
    )
