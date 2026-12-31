"""Unit tests for deterministic write path suggestions."""

from pathlib import Path

from agent_workflow.application.task import write_path_suggester as MODULE


def test_suggest_finds_reverse_import_and_test_patch_target(tmp_path: Path) -> None:
    (tmp_path / "src/pkg").mkdir(parents=True)
    (tmp_path / "tests/unit").mkdir(parents=True)
    (tmp_path / "src/pkg/budget.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "src/pkg/consumer.py").write_text(
        "from pkg.budget import VALUE\n", encoding="utf-8"
    )
    (tmp_path / "tests/unit/test_budget.py").write_text(
        'def test_it(monkeypatch):\n    monkeypatch.setattr("pkg.budget.VALUE", 2)\n',
        encoding="utf-8",
    )

    result = MODULE.suggest(tmp_path, ["src/pkg/budget.py"])

    assert "reverse_import" in result["references"]["source"][0]["reasons"]
    assert "src/pkg/consumer.py" in result["suggested_context_paths"]["source"]
    assert "monkeypatch_or_patch_target" in result["references"]["tests"][0]["reasons"]
    assert "tests/unit/test_budget.py" in result["suggested_context_paths"]["tests"]


def test_suggest_separates_affected_wiring_candidates_from_context(
    tmp_path: Path,
) -> None:
    (tmp_path / "src/agent_workflow/domain").mkdir(parents=True)
    (tmp_path / "src/agent_workflow/composition").mkdir(parents=True)
    (tmp_path / "src/agent_workflow/infrastructure/database/repositories").mkdir(
        parents=True
    )
    (tmp_path / "src/agent_workflow/domain/core.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )
    (tmp_path / "src/agent_workflow/composition/core_deps.py").write_text(
        "from agent_workflow.domain.core import VALUE\n", encoding="utf-8"
    )
    (
        tmp_path / "src/agent_workflow/infrastructure/database/repositories/core.py"
    ).write_text("from agent_workflow.domain.core import VALUE\n", encoding="utf-8")

    result = MODULE.suggest(tmp_path, ["src/agent_workflow/domain/core.py"])

    wiring = {item["path"] for item in result["suggested_wiring_paths"]}
    assert wiring == {
        "src/agent_workflow/composition/core_deps.py",
        "src/agent_workflow/infrastructure/database/repositories/core.py",
    }
    assert not wiring.intersection(result["suggested_context_paths"]["source"])


def test_suggest_marks_protected_direct_path_reference(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src/tool.py").write_text(
        'POLICY = "architecture/policy.toml"\n', encoding="utf-8"
    )

    result = MODULE.suggest(tmp_path, ["architecture/policy.toml"])

    assert result["suggested_allowed_write_paths"] == [
        {"path": "architecture/policy.toml", "protected": True}
    ]
    assert result["protected_paths_touched"] == ["architecture/policy.toml"]
    assert result["references"]["source"][0]["reasons"] == ["direct_path_or_filename"]


def test_suggest_ignores_bare_source_python_basenames_but_keeps_qualified_and_ast_refs(
    tmp_path: Path,
) -> None:
    (tmp_path / "src/pkg").mkdir(parents=True)
    (tmp_path / "tests/unit").mkdir(parents=True)
    (tmp_path / "src/pkg/models.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "src/pkg/tools.py").write_text(
        'MODEL = "models.py"\n', encoding="utf-8"
    )
    (tmp_path / "src/pkg/states.py").write_text(
        'MODEL = "src/pkg/models.py"\n', encoding="utf-8"
    )
    (tmp_path / "src/pkg/consumer.py").write_text(
        "from pkg.models import VALUE\n", encoding="utf-8"
    )
    (tmp_path / "tests/unit/test_models.py").write_text(
        "def test_patch(monkeypatch):\n"
        '    monkeypatch.setattr("pkg.models.VALUE", 2)\n',
        encoding="utf-8",
    )

    result = MODULE.suggest(tmp_path, ["src/pkg/models.py"])

    source_reasons = {
        item["path"]: set(item["reasons"]) for item in result["references"]["source"]
    }
    assert "src/pkg/tools.py" not in source_reasons
    assert source_reasons["src/pkg/states.py"] == {"direct_path_or_filename"}
    assert "reverse_import" in source_reasons["src/pkg/consumer.py"]
    test_reasons = {
        item["path"]: set(item["reasons"]) for item in result["references"]["tests"]
    }
    assert test_reasons["tests/unit/test_models.py"] == {"monkeypatch_or_patch_target"}


def test_suggest_scans_all_test_roots_and_limits_indirect_sources(
    tmp_path: Path,
) -> None:
    (tmp_path / "src/pkg").mkdir(parents=True)
    for root in ("tests", "tests/unit", "tests/integration", "tests/e2e"):
        (tmp_path / root).mkdir(parents=True, exist_ok=True)
    (tmp_path / "src/pkg/core.py").write_text("VALUE = 1\n", encoding="utf-8")
    for root in ("tests", "tests/unit", "tests/integration", "tests/e2e"):
        (tmp_path / root / "test_core.py").write_text(
            "from pkg.core import VALUE\n", encoding="utf-8"
        )
    for index in range(30):
        (tmp_path / f"src/pkg/consumer_{index:02}.py").write_text(
            "from pkg.core import VALUE\n", encoding="utf-8"
        )

    result = MODULE.suggest(tmp_path, ["src/pkg/core.py"])

    tests = result["suggested_context_paths"]["tests"]
    assert {
        "tests/test_core.py",
        "tests/unit/test_core.py",
        "tests/integration/test_core.py",
        "tests/e2e/test_core.py",
    } <= set(tests)
    assert len(result["suggested_context_paths"]["source"]) == 20


def test_task_warnings_separates_test_paths_from_source_paths(tmp_path: Path) -> None:
    (tmp_path / "src/pkg").mkdir(parents=True)
    (tmp_path / "tests/e2e").mkdir(parents=True)
    (tmp_path / "src/pkg/core.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "tests/e2e/test_core.py").write_text(
        "from pkg.core import VALUE\n", encoding="utf-8"
    )
    (tmp_path / "src/pkg/consumer.py").write_text(
        "from pkg.core import VALUE\n", encoding="utf-8"
    )

    source, tests, protected = MODULE.task_warnings(
        tmp_path, (), (), reference_paths=("src/pkg/core.py",)
    )

    assert source == ("src/pkg/consumer.py",)
    assert tests == ("tests/e2e/test_core.py",)
    assert protected == ()


def test_suggest_expands_directory_targets_to_find_root_tests(tmp_path: Path) -> None:
    (tmp_path / "src/pkg/runtime").mkdir(parents=True)
    (tmp_path / "tests/unit").mkdir(parents=True)
    (tmp_path / "src/pkg/runtime/engine.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests/test_runtime_e2e.py").write_text(
        "from pkg.runtime.engine import X\n", encoding="utf-8"
    )
    (tmp_path / "tests/unit/test_engine.py").write_text(
        "from pkg.runtime.engine import X\n", encoding="utf-8"
    )

    result = MODULE.suggest(tmp_path, ["src/pkg/runtime"])

    tests = result["suggested_context_paths"]["tests"]
    assert "tests/test_runtime_e2e.py" in tests
    assert "tests/unit/test_engine.py" in tests


def test_auto_merge_non_protected_tests_merges_uncovered_root_tests_only(
    tmp_path: Path,
) -> None:
    (tmp_path / "src/pkg/runtime").mkdir(parents=True)
    (tmp_path / "tests/unit").mkdir(parents=True)
    (tmp_path / "src/pkg/runtime/engine.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests/test_runtime_e2e.py").write_text(
        "from pkg.runtime.engine import X\n", encoding="utf-8"
    )
    (tmp_path / "tests/unit/test_engine.py").write_text(
        "from pkg.runtime.engine import X\n", encoding="utf-8"
    )

    merged, auto_added, missing_src, remaining_tests, protected = (
        MODULE.auto_merge_non_protected_tests(
            tmp_path,
            ("src/pkg/runtime", "tests/unit"),
            ("src/pkg/runtime/engine.py",),
        )
    )

    assert auto_added == ("tests/test_runtime_e2e.py",)
    assert merged == ("src/pkg/runtime", "tests/unit", "tests/test_runtime_e2e.py")
    assert remaining_tests == ()
    assert missing_src == ()
    assert protected == ()


def test_auto_merge_skips_when_no_tests_scope_declared(tmp_path: Path) -> None:
    (tmp_path / "src/pkg").mkdir(parents=True)
    (tmp_path / "tests").mkdir(parents=True)
    (tmp_path / "src/pkg/core.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests/test_core.py").write_text(
        "from pkg.core import X\n", encoding="utf-8"
    )

    merged, auto_added, _, remaining_tests, _ = MODULE.auto_merge_non_protected_tests(
        tmp_path, ("src/pkg/core.py",), ()
    )

    assert auto_added == ()
    assert merged == ("src/pkg/core.py",)
    assert remaining_tests == ("tests/test_core.py",)


def test_mcp_and_web_api_serialize_split_suggester_fields() -> None:
    from agent_workflow.application.task.backlog_dtos import TaskSummary
    from agent_workflow.domain.states import WorkflowStatus
    from agent_workflow.interfaces.mcp.tools import _task_summary_response
    from agent_workflow.interfaces.web_api.schemas import serialize_task_summary

    summary = TaskSummary(
        task_id="T-1",
        title="Title",
        status=WorkflowStatus.DRAFT,
        repository="builacviet/agent-workflow",
        branch="codex/t1",
        base_sha=None,
        requested_effort="medium",
        risk_level="medium",
        priority=50,
        parent_task_id=None,
        depends_on=(),
        dependencies_met=True,
        allowed_write_paths=("src/a.py", "tests/unit", "tests/test_a.py"),
        created_at=1.0,
        updated_at=1.0,
        suggested_missing_paths=("src/b.py",),
        suggested_missing_source_paths=("src/b.py",),
        suggested_missing_test_paths=(),
        auto_added_test_paths=("tests/test_a.py",),
        protected_paths_warning=(),
    )

    for payload in (_task_summary_response(summary), serialize_task_summary(summary)):
        assert payload["suggested_missing_source_paths"] == ["src/b.py"]
        assert payload["suggested_missing_test_paths"] == []
        assert payload["auto_added_test_paths"] == ["tests/test_a.py"]
        assert payload["suggested_missing_paths"] == ["src/b.py"]


def test_auto_merge_blocks_protected_gate_tests_and_conftest(tmp_path: Path) -> None:
    (tmp_path / "src/pkg").mkdir(parents=True)
    (tmp_path / "tests/unit").mkdir(parents=True)
    (tmp_path / "tests/policy").mkdir(parents=True)
    (tmp_path / "src/pkg/core.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests/conftest.py").write_text(
        "from pkg.core import X\n", encoding="utf-8"
    )
    (tmp_path / "tests/policy/test_architecture_policy.py").write_text(
        "from pkg.core import X\n", encoding="utf-8"
    )
    (tmp_path / "tests/policy/test_trusted_git_boundary.py").write_text(
        "from pkg.core import X\n", encoding="utf-8"
    )
    (tmp_path / "tests/test_normal_core.py").write_text(
        "from pkg.core import X\n", encoding="utf-8"
    )

    merged, auto_added, _, remaining_tests, protected = (
        MODULE.auto_merge_non_protected_tests(
            tmp_path, ("src/pkg", "tests/unit"), ("src/pkg/core.py",)
        )
    )

    assert auto_added == ("tests/test_normal_core.py",)
    assert "tests/test_normal_core.py" in merged
    for blocked in (
        "tests/conftest.py",
        "tests/policy/test_architecture_policy.py",
        "tests/policy/test_trusted_git_boundary.py",
    ):
        assert blocked not in merged
        assert blocked in remaining_tests
        assert blocked in protected


def test_auto_merge_ignores_context_only_tests_and_excludes_e2e_by_default(
    tmp_path: Path,
) -> None:
    (tmp_path / "src/pkg").mkdir(parents=True)
    (tmp_path / "tests/unit").mkdir(parents=True)
    (tmp_path / "tests/e2e").mkdir(parents=True)
    (tmp_path / "tests/policy").mkdir(parents=True)
    (tmp_path / "src/pkg/write_mod.py").write_text("W = 1\n", encoding="utf-8")
    (tmp_path / "src/pkg/ctx_mod.py").write_text("C = 1\n", encoding="utf-8")
    (tmp_path / "tests/test_write_only.py").write_text(
        "from pkg.write_mod import W\n", encoding="utf-8"
    )
    (tmp_path / "tests/test_context_only.py").write_text(
        "from pkg.ctx_mod import C\n", encoding="utf-8"
    )
    (tmp_path / "tests/e2e/test_write_e2e.py").write_text(
        "from pkg.write_mod import W\n", encoding="utf-8"
    )
    (tmp_path / "tests/policy/test_gate.py").write_text(
        "from pkg.write_mod import W\n", encoding="utf-8"
    )

    merged, auto_added, _, remaining_tests, _ = MODULE.auto_merge_non_protected_tests(
        tmp_path,
        ("src/pkg/write_mod.py", "tests/unit"),
        ("src/pkg/ctx_mod.py",),
    )

    assert auto_added == ("tests/test_write_only.py",)
    assert "tests/test_write_only.py" in merged
    assert "tests/test_context_only.py" not in merged
    assert "tests/e2e/test_write_e2e.py" not in merged
    assert "tests/policy/test_gate.py" not in merged
    assert set(remaining_tests) == {
        "tests/test_context_only.py",
        "tests/e2e/test_write_e2e.py",
        "tests/policy/test_gate.py",
    }

    # Explicit tests/e2e scope allows auto-merging e2e tests referenced by write paths.
    merged_e2e, added_e2e, _, _, _ = MODULE.auto_merge_non_protected_tests(
        tmp_path,
        ("src/pkg/write_mod.py", "tests/unit", "tests/e2e/test_other_e2e.py"),
        ("src/pkg/ctx_mod.py",),
    )
    assert "tests/e2e/test_write_e2e.py" in added_e2e
    assert "tests/e2e/test_write_e2e.py" in merged_e2e
    assert "tests/policy/test_gate.py" not in merged_e2e


def test_no_scope_explosion_on_real_repo_and_fast_runtime() -> None:
    import time

    repo_root = Path(__file__).resolve().parents[3]
    started = time.monotonic()
    merged, auto_added, _, _, protected = MODULE.auto_merge_non_protected_tests(
        repo_root,
        ("src/agent_workflow/application/task/write_path_suggester.py", "tests/unit"),
        ("src/agent_workflow/application/task/write_path_suggester.py",),
    )
    elapsed = time.monotonic() - started

    assert elapsed < 10.0
    assert len(auto_added) < 10
    assert "tests/policy/test_architecture_policy.py" not in merged
    assert "tests/conftest.py" not in merged
    assert "tests/policy/test_prompt_instruction_injection.py" not in merged
    assert "tests/policy/test_trusted_git_boundary.py" not in merged
    assert isinstance(protected, tuple)


def test_create_and_update_use_cases_persist_auto_added_tests(
    tmp_path: Path, monkeypatch
) -> None:
    from agent_workflow.application.task.backlog_dtos import (
        CreateTaskInput,
        UpdateTaskInput,
    )
    from agent_workflow.application.task.use_cases.create_task import CreateTaskUseCase
    from agent_workflow.application.task.use_cases.update_task import UpdateTaskUseCase
    from tests.unit.application.task.test_create_task import (
        FakeUoW,
        InMemoryBacklogRepo,
    )

    (tmp_path / "src/pkg/mod").mkdir(parents=True)
    (tmp_path / "tests/unit").mkdir(parents=True)
    (tmp_path / "src/pkg/mod/worker.py").write_text("VAL = 1\n", encoding="utf-8")
    (tmp_path / "tests/test_worker_root.py").write_text(
        "from pkg.mod.worker import VAL\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    uow = FakeUoW()
    repo = InMemoryBacklogRepo()
    created = CreateTaskUseCase(uow, repo).execute(
        CreateTaskInput(
            task_id="T-AUTO",
            title="Auto test merge",
            description="Desc",
            acceptance_criteria=("AC",),
            definition_of_done="DoD",
            repository="builacviet/agent-workflow",
            requested_effort="medium",
            risk_level="medium",
            require_verified_effort=False,
            context_paths=("src/pkg/mod/worker.py",),
            allowed_write_paths=("src/pkg/mod", "tests/unit"),
        )
    )
    assert created.auto_added_test_paths == ("tests/test_worker_root.py",)
    assert "tests/test_worker_root.py" in created.allowed_write_paths
    assert "tests/test_worker_root.py" in repo.tasks["T-AUTO"].allowed_write_paths

    updated = UpdateTaskUseCase(uow, repo).execute(
        UpdateTaskInput(
            task_id="T-AUTO",
            allowed_write_paths=("src/pkg/mod", "tests/unit"),
            context_paths=("src/pkg/mod/worker.py",),
        )
    )
    assert updated.auto_added_test_paths == ("tests/test_worker_root.py",)
    assert "tests/test_worker_root.py" in updated.allowed_write_paths
    assert "tests/test_worker_root.py" in repo.tasks["T-AUTO"].allowed_write_paths
