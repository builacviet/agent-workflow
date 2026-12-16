"""Unit tests for deterministic ruff formatting in agent_runtime CLI."""

from pathlib import Path
from unittest.mock import Mock

from agent_workflow.workers.agent_runtime.interfaces import cli


def test_snapshot_python_files_skips_ignored_dirs_and_non_py(tmp_path: Path):
    for ignored in (".git", "__pycache__", ".pytest_cache", ".venv"):
        ignored_dir = tmp_path / ignored
        ignored_dir.mkdir()
        (ignored_dir / "ignored.py").write_text("x = 1\n", encoding="utf-8")

    (tmp_path / "README.md").write_text("docs\n", encoding="utf-8")
    pkg = tmp_path / "src"
    pkg.mkdir()
    target = pkg / "mod.py"
    target.write_text("x = 1\n", encoding="utf-8")

    snapshot = cli._snapshot_python_files(tmp_path)
    assert list(snapshot) == ["src/mod.py"]
    stat = target.stat()
    assert snapshot["src/mod.py"] == (stat.st_mtime_ns, stat.st_size)
    assert cli._snapshot_python_files(tmp_path / "missing") == {}


def test_format_modified_python_files_runs_ruff_only_on_changed(
    tmp_path: Path, monkeypatch
):
    unchanged = tmp_path / "unchanged.py"
    unchanged.write_text("x = 1\n", encoding="utf-8")
    modified = tmp_path / "modified.py"
    modified.write_text("x = 1\n", encoding="utf-8")

    before = cli._snapshot_python_files(tmp_path)

    modified.write_text("x = 200\n", encoding="utf-8")
    created = tmp_path / "sub" / "created.py"
    created.parent.mkdir()
    created.write_text("y = 3\n", encoding="utf-8")
    after = cli._snapshot_python_files(tmp_path)

    run_mock = Mock()
    monkeypatch.setattr(cli.subprocess, "run", run_mock)

    cli._format_modified_python_files(tmp_path, before, after)

    assert [call.args[0] for call in run_mock.call_args_list] == [
        [
            "ruff",
            "check",
            "--no-cache",
            "--fix",
            "--quiet",
            "--",
            "modified.py",
            "sub/created.py",
        ],
        [
            "ruff",
            "format",
            "--no-cache",
            "--quiet",
            "--",
            "modified.py",
            "sub/created.py",
        ],
    ]
    assert all(call.kwargs["cwd"] == tmp_path for call in run_mock.call_args_list)


def test_format_modified_python_files_noop_and_best_effort_when_ruff_missing(
    tmp_path: Path, monkeypatch
):
    run_mock = Mock(side_effect=FileNotFoundError("ruff not found"))
    monkeypatch.setattr(cli.subprocess, "run", run_mock)

    cli._format_modified_python_files(tmp_path, {"a.py": (1, 10)}, {"a.py": (1, 10)})
    run_mock.assert_not_called()

    cli._format_modified_python_files(tmp_path, {"a.py": (1, 10)}, {"a.py": (2, 12)})
    run_mock.assert_called_once()


def test_main_code_runs_ruff_only_on_zero_exit(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cli.sys, "argv", ["cli", "code"])
    monkeypatch.setenv("WFC_PLUGIN_RUNTIME", "codex")
    monkeypatch.setitem(cli._CODE_AGENT_FACTORIES, "codex", lambda: object())
    monkeypatch.setattr(
        cli, "Path", lambda *args: tmp_path if args == ("/workspace",) else Path(*args)
    )

    format_mock = Mock()
    monkeypatch.setattr(cli, "_format_modified_python_files", format_mock)

    monkeypatch.setattr(cli, "execute_main", lambda use_case: 1)
    assert cli.main() == 1
    format_mock.assert_not_called()

    monkeypatch.setattr(cli, "execute_main", lambda use_case: 0)
    assert cli.main() == 0
    format_mock.assert_called_once()


def test_ruff_cache_ignored_in_repository_and_workspace(tmp_path: Path):
    from agent_workflow.infrastructure.runtime import workspace
    from agent_workflow.workers.trusted_git.infrastructure import repository

    assert ".ruff_cache" in repository.GENERATED
    assert ".ruff_cache" in workspace.GENERATED

    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    digest_without_cache = workspace.source_digest(tmp_path)

    ruff_cache = tmp_path / ".ruff_cache"
    ruff_cache.mkdir()
    (ruff_cache / "CACHEDIR.TAG").write_text("tag\n", encoding="utf-8")
    assert workspace.source_digest(tmp_path) == digest_without_cache
