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
