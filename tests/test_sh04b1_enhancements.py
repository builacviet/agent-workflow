"""Focused tests for SH-04B-1 enhancements (AC-04, AC-05, AC-06, AC-07)."""

from __future__ import annotations

import os
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workflow.application.exceptions import ApplicationError
from agent_workflow.application.runtime.services.agent_execution import (
    _select_scoped_test_targets,
)
from agent_workflow.infrastructure.review import bundle_builder
from agent_workflow.interfaces.cli import controller_cli
from agent_workflow.workers.trusted_git.application.contracts import (
    Change,
    PublicationReceipt,
    PublishContext,
    PublishRequest,
)
from agent_workflow.workers.trusted_git.application.publish import PublishUseCase


def test_controller_cli_env_file_does_not_overwrite_existing_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "controller-host.env"
    env_file.write_text(
        "# comment\n"
        "SH04B1_NEW_KEY=loaded-value\n"
        'SH04B1_QUOTED="quoted-value"\n'
        "SH04B1_EXISTING=from-file\n",
        encoding="utf-8",
    )
    config_path = tmp_path / "agent-workflow.yaml"
    config_path.write_text("version: 1\n", encoding="utf-8")

    monkeypatch.setenv("SH04B1_EXISTING", "already-set")
    monkeypatch.delenv("SH04B1_NEW_KEY", raising=False)
    monkeypatch.delenv("SH04B1_QUOTED", raising=False)
    monkeypatch.setattr(
        controller_cli,
        "read_controller_config",
        lambda path, mode: SimpleNamespace(path=path, mode=mode),
    )
    captured: list[str] = []
    monkeypatch.setattr(
        controller_cli.ci_controller,
        "run_ci_command",
        lambda **_kwargs: captured.append(os.environ.get("SH04B1_NEW_KEY", "")),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "agent-workflow",
            str(config_path),
            "--ci-once",
            "--env-file",
            str(env_file),
        ],
    )

    controller_cli.run_controller_cli(
        compose_ci=lambda _s: nullcontext(),
        compose_dispatch=lambda _s: nullcontext(),
        log_scope=lambda: nullcontext(),
    )

    assert captured == ["loaded-value"]
    assert os.environ["SH04B1_QUOTED"] == "quoted-value"
    assert os.environ["SH04B1_EXISTING"] == "already-set"


def test_select_scoped_test_targets_expands_dir_excludes_sandbox_and_falls_back(
    tmp_path: Path,
) -> None:
    tests_dir = tmp_path / "tests"
    (tests_dir / "unit").mkdir(parents=True)
    (tests_dir / "test_architecture_boundary.py").touch()
    (tests_dir / "test_universal_sandbox.py").touch()
    (tests_dir / "test_sandbox_state_paths.py").touch()
    (tests_dir / "unit" / "test_feature.py").touch()

    resolved = _select_scoped_test_targets(
        tmp_path,
        ["tests/"],
        [],
        [],
    )
    assert resolved == (
        "tests/test_architecture_boundary.py",
        "tests/unit/test_feature.py",
    )

    fallback = _select_scoped_test_targets(
        tmp_path,
        ["tests/test_universal_sandbox.py"],
        ["src/agent_workflow/app.py"],
        [],
    )
    assert fallback == ("tests/test_architecture_boundary.py",)


def test_publish_use_case_preserves_handoff_uses_title_and_deterministic_body() -> None:
    staged_entries: list[Change] = []
    published_calls: list[tuple[str, str, str]] = []

    coder_handoff = Change(
        ".handoff/SH-04B-1.md",
        b"# SH-04B-1\n\nImplemented DRY helpers and verified locally.\n",
        "100644",
    )
    code_change = Change("src/agent_workflow/a.py", b"x = 1\n", "100644")

    def publish(_selected, branch: str, title: str, body: str) -> PublicationReceipt:
        published_calls.append((branch, title, body))
        return PublicationReceipt(
            99, "https://github.com/builacviet/agent-workflow/pull/99"
        )

    case = PublishUseCase(
        client=SimpleNamespace(select=lambda _b: None, publish=publish),
        workspace=SimpleNamespace(
            collect=lambda _sha, _paths: (code_change, coder_handoff),
            stage=lambda entries: staged_entries.extend(entries),
            commit=lambda _task_id: "c" * 40,
            push=lambda _branch: None,
        ),
        writable=lambda *_args: True,
        verify=lambda *_args: None,
    )
    request = PublishRequest(
        PublishContext(
            repository="builacviet/agent-workflow",
            branch="codex/sh-04b-1",
            base_sha="a" * 40,
            task_id="SH-04B-1",
            context_paths=(),
            current_head_sha=None,
            status="AWAITING_HANDOFF",
            completed_review_rounds=0,
            title="Multi-Runtime DRY & Cleanup",
        ),
        input_sha="a" * 40,
        write_paths=("src/agent_workflow/", ".handoff/SH-04B-1.md"),
        handoff_path=".handoff/SH-04B-1.md",
        test_summary="pytest -q: 10 passed",
    )

    result = case.execute(request)

    assert result.pr_url.endswith("/99")
    handoff_entry = next(e for e in staged_entries if e.path == ".handoff/SH-04B-1.md")
    handoff_text = handoff_entry.content.decode("utf-8")
    assert "Implemented DRY helpers and verified locally." in handoff_text
    assert "## Controller Verification" in handoff_text
    assert "Tests: pytest -q: 10 passed" in handoff_text

    assert len(published_calls) == 1
    branch, pr_title, pr_body = published_calls[0]
    assert branch == "codex/sh-04b-1"
    assert pr_title == "SH-04B-1: Multi-Runtime DRY & Cleanup"
    assert "Title: Multi-Runtime DRY & Cleanup" in pr_body
    assert "Worker handoff SHA: " + ("c" * 40) in pr_body
    assert "## Handoff Summary" in pr_body
    assert "Implemented DRY helpers and verified locally." in pr_body


def test_bundle_builder_verify_commit_exists_auto_fetches_missing_sha(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    sha = "d" * 40

    def fake_run_git(_repo: Path, args: list[str]) -> str:
        calls.append(args)
        if args[0] == "cat-file" and len(calls) == 1:
            raise ApplicationError("git cat-file failed (exit 128)")
        return ""

    monkeypatch.setattr(bundle_builder, "_run_git", fake_run_git)

    bundle_builder._verify_commit_exists(tmp_path, sha, branch="codex/sh-04b-1")

    assert calls == [
        ["cat-file", "-e", f"{sha}^{{commit}}"],
        ["fetch", "origin", "codex/sh-04b-1"],
        ["cat-file", "-e", f"{sha}^{{commit}}"],
    ]
