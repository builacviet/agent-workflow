"""Unit tests for diff-aware and retry-prioritized scoped local test selection."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import (
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.dtos import RuntimePlan, RuntimeSpec
from agent_workflow.application.runtime.ports import IRuntimeEngine
from agent_workflow.application.runtime.services.agent_execution import (
    AgentExecutionService,
    _select_scoped_test_targets,
)
from agent_workflow.application.runtime.services.test_retry import (
    extract_failed_test_paths,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus

TASK_ID = "SH-06-5"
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
    branch="codex/sh-06-5",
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
ASSIGNMENT = {
    "task_id": TASK_ID,
    "status": WorkflowStatus.READY,
    "completed_review_rounds": 0,
    "base_sha": INPUT_SHA,
    "current_head_sha": None,
    "details": DETAILS,
}


def _populate_many_tests(root: Path, count: int = 60) -> None:
    unit_dir = root / "tests" / "unit"
    unit_dir.mkdir(parents=True, exist_ok=True)
    for idx in range(count):
        (unit_dir / f"test_unrelated_{idx:03d}.py").write_text(
            "def test_ok():\n    assert True\n", encoding="utf-8"
        )


def _make_test_failure(excerpt: str, *, returncode: int = 1) -> RuntimeExecutionError:
    exc = RuntimeExecutionError(f"test container failed (exit {returncode})")
    setattr(exc, "container_returncode", returncode)
    setattr(exc, "container_duration_ms", 50.0)
    setattr(exc, "container_output_excerpt", excerpt)
    setattr(exc, "container_stderr_tail", excerpt)
    setattr(exc, "container_timed_out", False)
    return exc


def _build_service(
    source_dir: Path,
    *,
    write_paths: list[str],
    mapped_test_paths: tuple[str, ...] = (),
    on_code: callable,
    test_outcomes: list[object],
):
    test_payloads: list[dict[str, list[str]]] = []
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

    def _run_code(claim, source, plan, request, prompt, approved_image_id):
        on_code(source, len(test_payloads))
        return b"{}", "sha256:" + "d" * 64

    engine.run_code.side_effect = _run_code

    def _run_stage(claim, stage_or_source, mode, payload=""):
        if mode == "test":
            test_payloads.append(json.loads(payload))
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        return b"{}"

    engine.run_stage.side_effect = _run_stage

    workspace = Mock()
    stage_dir = source_dir.parent / "stage"
    stage_dir.mkdir(parents=True, exist_ok=True)
    envelope = {
        "write_paths": list(write_paths),
        "handoff_path": f".handoff/{TASK_ID}.md",
    }
    workspace.prepare_stage.return_value = (stage_dir, envelope)
    workspace.source.return_value = source_dir

    def _source_digest(_source):
        digest_counter["n"] += 1
        return f"digest-{digest_counter['n']}"

    workspace.source_digest.side_effect = _source_digest
    workspace.check_source_digest.return_value = None
    workspace.validated_result.return_value = SimpleNamespace(
        head_sha=HEAD_SHA,
        pr_url="https://github.com/builacviet/agent-workflow/pull/99",
    )

    context_payload = {
        "task_id": TASK_ID,
        "repository": TASK.repository,
        "branch": TASK.branch,
        "base_sha": INPUT_SHA,
        "current_head_sha": None,
        "status": WorkflowStatus.READY,
        "completed_review_rounds": 0,
        "allowed_write_paths": list(write_paths),
        "context_paths": [],
        "handoff_path": f".handoff/{TASK_ID}.md",
    }

    compiler = Mock()
    compiler.compile_and_stage.return_value = (
        stage_dir / "brief.json",
        SimpleNamespace(
            context_files=(),
            mapped_test_paths=mapped_test_paths,
            truncated=False,
        ),
    )

    handoff = Mock()
    handoff_cm = Mock()
    handoff_cm.__enter__ = Mock(return_value=handoff)
    handoff_cm.__exit__ = Mock(return_value=False)

    service = AgentExecutionService(
        adapter_factory=lambda _g: SimpleNamespace(engine=engine, workspace=workspace),
        runtime_spec=lambda: RuntimeSpec("codex", "openai", "gpt-5", "medium"),
        registry=Mock(
            plan=Mock(return_value=RuntimePlan(("codex",))),
            approved_image_id=Mock(return_value="sha256:" + "d" * 64),
            result=Mock(
                return_value=SimpleNamespace(
                    declared_runtime_version="1.0.0",
                    observed_image_id="sha256:" + "d" * 64,
                    telemetry="{}",
                )
            ),
        ),
        assignment_payload=lambda _d: dict(context_payload),
        dispatch=Mock(),
        handoff_provider=lambda: handoff_cm,
        require_ci_tracking=False,
        context_compiler=compiler,
    )
    return service, test_payloads, engine


def test_broad_tests_write_path_narrows_to_changed_and_mapped_tests(
    tmp_path: Path,
) -> None:
    _populate_many_tests(tmp_path, count=60)
    (tmp_path / "tests" / "unit" / "test_changed.py").write_text(
        "def test_changed():\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / "tests" / "unit" / "test_added.py").write_text(
        "def test_added():\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / "tests" / "unit" / "test_mapped_target.py").write_text(
        "def test_mapped():\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / "tests" / "unit" / "test_alpha_consumer.py").write_text(
        "from agent_workflow.pkg.alpha import fn\n", encoding="utf-8"
    )

    targets = _select_scoped_test_targets(
        tmp_path,
        ["tests", "src/agent_workflow"],
        [],
        ["tests/unit/test_mapped_target.py"],
        changed_paths=[
            "src/agent_workflow/pkg/alpha.py",
            "tests/unit/test_changed.py",
            "tests/unit/test_added.py",
        ],
    )

    assert targets == (
        "tests/unit/test_added.py",
        "tests/unit/test_alpha_consumer.py",
        "tests/unit/test_changed.py",
        "tests/unit/test_mapped_target.py",
    )
    assert len(targets) == 4


def test_extract_failed_test_paths_parses_pytest_outputs_and_rejects_unsafe() -> None:
    excerpt = (
        "FAILED tests/unit/test_one.py::test_a - AssertionError\n"
        "ERROR tests/unit/test_two.py::TestCls::test_b\n"
        "tests/unit/test_three.py:42: ValueError\n"
        "FAILED tests/../test_escape.py::test_bad\n"
        "FAILED tests/conftest.py::fixture\n"
        "FAILED src/not_a_test.py::fn\n"
    )
    exc = _make_test_failure(excerpt)
    assert extract_failed_test_paths(exc, summary=excerpt) == (
        "tests/unit/test_one.py",
        "tests/unit/test_three.py",
        "tests/unit/test_two.py",
    )


def test_retry_prioritizes_failed_and_changed_tests(tmp_path: Path) -> None:
    _populate_many_tests(tmp_path, count=60)
    for name in ("test_changed.py", "test_failed.py", "test_passed_mapped.py"):
        (tmp_path / "tests" / "unit" / name).write_text(
            "def test_ok():\n    assert True\n", encoding="utf-8"
        )

    targets = _select_scoped_test_targets(
        tmp_path,
        ["tests"],
        [],
        ["tests/unit/test_passed_mapped.py"],
        changed_paths=["src/agent_workflow/foo.py", "tests/unit/test_changed.py"],
        failed_test_paths=["tests/unit/test_failed.py"],
    )

    assert targets == (
        "tests/unit/test_changed.py",
        "tests/unit/test_failed.py",
    )


def test_execute_phases_narrows_broad_tests_and_retry_targets(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _populate_many_tests(source, count=60)
    (source / "src" / "agent_workflow").mkdir(parents=True)
    (source / "src" / "agent_workflow" / "mod.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )
    (source / "tests" / "unit" / "test_mod.py").write_text(
        "def test_mod():\n    assert True\n", encoding="utf-8"
    )
    (source / "tests" / "unit" / "test_mapped_fail.py").write_text(
        "def test_fail():\n    assert True\n", encoding="utf-8"
    )
    (source / "tests" / "unit" / "test_mapped_pass.py").write_text(
        "def test_pass():\n    assert True\n", encoding="utf-8"
    )

    def _on_code(src: Path, round_idx: int) -> None:
        if round_idx == 0:
            (src / "tests" / "unit" / "test_mod.py").write_text(
                "def test_mod():\n    assert 1 == 1\n", encoding="utf-8"
            )
        else:
            (src / "src" / "agent_workflow" / "mod.py").write_text(
                "VALUE = 2\n", encoding="utf-8"
            )

    failure = _make_test_failure(
        "FAILED tests/unit/test_mapped_fail.py::test_fail - AssertionError"
    )
    service, test_payloads, _engine = _build_service(
        source,
        write_paths=["tests"],
        mapped_test_paths=(
            "tests/unit/test_mapped_fail.py",
            "tests/unit/test_mapped_pass.py",
        ),
        on_code=_on_code,
        test_outcomes=[failure, b"ok", b"ok"],
    )

    assert service.execute(CLAIM, ASSIGNMENT, lambda: None).head_sha == HEAD_SHA
    assert len(test_payloads) == 3
    assert test_payloads[0]["targets"] == [
        "tests/unit/test_mapped_fail.py",
        "tests/unit/test_mapped_pass.py",
        "tests/unit/test_mod.py",
    ]
    assert test_payloads[1]["targets"] == [
        "tests/unit/test_mapped_fail.py::test_fail",
    ]
    assert test_payloads[2]["targets"] == [
        "tests/unit/test_mapped_fail.py",
        "tests/unit/test_mapped_pass.py",
        "tests/unit/test_mod.py",
    ]


def test_fail_closed_when_no_test_targets_resolve(tmp_path: Path) -> None:
    source = tmp_path / "source"
    (source / "src" / "agent_workflow").mkdir(parents=True)
    (source / "tests").mkdir(parents=True)
    (source / "src" / "agent_workflow" / "mod.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )

    assert (
        _select_scoped_test_targets(
            source,
            ["tests"],
            [],
            [],
            changed_paths=["src/agent_workflow/mod.py"],
        )
        == ()
    )

    def _on_code(src: Path, _round_idx: int) -> None:
        (src / "src" / "agent_workflow" / "mod.py").write_text(
            "VALUE = 2\n", encoding="utf-8"
        )

    service, test_payloads, engine = _build_service(
        source,
        write_paths=["tests"],
        mapped_test_paths=(),
        on_code=_on_code,
        test_outcomes=[b"ok"],
    )

    with pytest.raises(
        RuntimeContractError, match="no scoped test targets resolved for dispatch"
    ):
        service.execute(CLAIM, ASSIGNMENT, lambda: None)

    assert test_payloads == []
    assert all(call.args[2] != "publish" for call in engine.run_stage.call_args_list)


def test_excludes_live_postgres_tests_but_keeps_offline_migration_tests(
    tmp_path: Path,
) -> None:
    pg_dir = tmp_path / "tests" / "integration" / "postgres"
    pg_dir.mkdir(parents=True)
    for name in (
        "test_pg_migrations.py",
        "test_dynamic_config_live.py",
        "test_sqlalchemy_uow_live.py",
    ):
        (pg_dir / name).write_text(
            "def test_ok():\n    assert True\n", encoding="utf-8"
        )

    targets = _select_scoped_test_targets(
        tmp_path,
        ["tests/integration/postgres"],
        [],
        ["tests/integration/postgres/test_dynamic_config_live.py"],
        changed_paths=[
            "tests/integration/postgres/test_pg_migrations.py",
            "tests/integration/postgres/test_sqlalchemy_uow_live.py",
        ],
    )

    assert targets == ("tests/integration/postgres/test_pg_migrations.py",)


def test_stem_matching_uses_boundaries_with_ast_imports_primary(
    tmp_path: Path,
) -> None:
    unit_dir = tmp_path / "tests" / "unit"
    unit_dir.mkdir(parents=True)
    (unit_dir / "test_mod.py").write_text(
        "def test_exact():\n    assert True\n", encoding="utf-8"
    )
    (unit_dir / "test_mod_helpers.py").write_text(
        "def test_prefix():\n    assert True\n", encoding="utf-8"
    )
    (unit_dir / "test_model.py").write_text(
        "def test_broad_substring():\n    assert True\n", encoding="utf-8"
    )
    (unit_dir / "test_module.py").write_text(
        "def test_other_substring():\n    assert True\n", encoding="utf-8"
    )
    (unit_dir / "test_other_mod.py").write_text(
        "def test_suffix_substring():\n    assert True\n", encoding="utf-8"
    )
    (unit_dir / "test_consumer.py").write_text(
        "from agent_workflow.pkg.mod import helper\n", encoding="utf-8"
    )

    targets = _select_scoped_test_targets(
        tmp_path,
        ["src/agent_workflow/pkg"],
        [],
        [],
        changed_paths=["src/agent_workflow/pkg/mod.py"],
    )

    assert targets == (
        "tests/unit/test_consumer.py",
        "tests/unit/test_mod.py",
        "tests/unit/test_mod_helpers.py",
    )


def test_changed_paths_skips_unrelated_explicit_write_and_context_tests(
    tmp_path: Path,
) -> None:
    unit_dir = tmp_path / "tests" / "unit"
    unit_dir.mkdir(parents=True)
    for name in ("test_changed.py", "test_auto_added_1.py", "test_context_only.py"):
        (unit_dir / name).write_text(
            "def test_ok():\n    assert True\n", encoding="utf-8"
        )

    targets = _select_scoped_test_targets(
        tmp_path,
        ["tests/unit/test_changed.py", "tests/unit/test_auto_added_1.py"],
        ["tests/unit/test_context_only.py"],
        (),
        changed_paths=["tests/unit/test_changed.py"],
    )

    assert targets == ("tests/unit/test_changed.py",)


def test_changed_paths_falls_back_to_write_and_context_tests_when_no_direct_match(
    tmp_path: Path,
) -> None:
    unit_dir = tmp_path / "tests" / "unit"
    unit_dir.mkdir(parents=True)
    (unit_dir / "test_fallback_ctx.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )

    targets = _select_scoped_test_targets(
        tmp_path,
        ["src/agent_workflow/unmapped.py"],
        ["tests/unit/test_fallback_ctx.py"],
        (),
        changed_paths=["src/agent_workflow/unmapped.py"],
    )

    assert targets == ("tests/unit/test_fallback_ctx.py",)
