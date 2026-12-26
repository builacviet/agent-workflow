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
