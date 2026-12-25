"""Unit tests for deterministic write path suggestions."""

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "suggest_write_paths.py"
SPEC = importlib.util.spec_from_file_location("suggest_write_paths", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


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
