"""Offline worker execution checks with synthetic auth and a fake process only."""

import subprocess
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_workflow.application.exceptions import RuntimeExecutionError
from agent_workflow.contracts.agent_runtime import AgentSpec, ExecuteAgentRequest
from agent_workflow.workers.agent_runtime.composition.dependencies import (
    create_codex_execute_agent,
)
from agent_workflow.workers.agent_runtime.infrastructure import codex_executor as module


@pytest.fixture
def execution(tmp_path, monkeypatch):
    home, auth = tmp_path / "home", tmp_path / "auth"
    auth.mkdir()
    (auth / "auth.json").write_text("{}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(auth))
    monkeypatch.setenv("WFC_CODEX_MODEL", "gpt-6-luna")
    monkeypatch.setenv("WFC_RUNTIME_SECONDS", "30")
    monkeypatch.setenv("CODEX_API_KEY", "synthetic-canary")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-canary")
    monkeypatch.setattr(module.time, "time", lambda: 100)
    process = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(module.subprocess, "run", process)
    request = ExecuteAgentRequest(
        1,
        "a" * 32,
        "b" * 40,
        AgentSpec("codex", "openai", "gpt-6-luna", None),
        "dev",
        "opaque λ prompt",
        110,
    )
    return request, process, auth, home


def test_fixed_flags_workspace_auth_and_bounded_output(execution):
    request, process, auth, home = execution
    app = create_codex_execute_agent()
    process.assert_not_called()
    result = app.execute(request)
    assert result.declared_runtime_version == "0.161.0"
    assert result.spec == request.spec
    args, kwargs = process.call_args
    assert args == (
        [
            "codex",
            "exec",
            "-c",
            'cli_auth_credentials_store="file"',
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "--sandbox",
            "workspace-write",
            "--model",
            "gpt-6-luna",
            "-",
        ],
    )
    assert kwargs["input"] == request.prompt
    assert kwargs["cwd"] == "/workspace"
    assert kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["timeout"] == 10
    assert kwargs["check"] is False and kwargs["text"] is True
    assert not {"CODEX_API_KEY", "OPENAI_API_KEY"} & kwargs["env"].keys()
    assert kwargs["env"]["HOME"] == str(home)
    assert kwargs["env"]["CODEX_HOME"] == str(auth)
    assert home.is_dir()
    process.assert_called_once()


@pytest.mark.parametrize(
    "failure",
    [
        "missing",
        "symlink",
        "directory",
        "override",
        "timeout",
        "nonzero",
        "boolean",
        "expired",
        "bad_limit",
        "zero_limit",
    ],
)
def test_failures_no_fallback_or_retry(execution, monkeypatch, failure):
    request, process, auth, home = execution
    if failure in {"missing", "symlink", "directory"}:
        (auth / "auth.json").unlink()
        if failure == "symlink":
            target = auth / "synthetic.json"
            target.write_text("{}")
            (auth / "auth.json").symlink_to(target)
        if failure == "directory":
            (auth / "auth.json").mkdir()
    elif failure == "override":
        monkeypatch.setenv("WFC_CODEX_MODEL", "other")
    elif failure == "timeout":
        process.side_effect = subprocess.TimeoutExpired("secret-canary", 10)
    elif failure in {"nonzero", "boolean"}:
        process.return_value.returncode = 1 if failure == "nonzero" else False
    elif failure == "expired":
        request = replace(request, deadline=100)
    else:
        monkeypatch.setenv(
            "WFC_RUNTIME_SECONDS", "invalid" if failure == "bad_limit" else "0"
        )
    with pytest.raises(RuntimeExecutionError) as error:
        module.CodexCliExecutor().execute(request)
    assert "canary" not in str(error.value)
    assert process.call_count == (
        1 if failure in {"timeout", "nonzero", "boolean"} else 0
    )


@pytest.mark.parametrize(
    "spec",
    [
        AgentSpec("other", "openai", "gpt-6-luna", None),
        AgentSpec("codex", "other", "gpt-6-luna", None),
        AgentSpec("codex", "openai", "gpt-6-luna", "high"),
    ],
)
def test_unsupported_selection_before_process(execution, spec):
    request, process, *_ = execution
    with pytest.raises(RuntimeExecutionError):
        module.CodexCliExecutor().execute(replace(request, spec=spec))
    process.assert_not_called()


@pytest.mark.parametrize(
    "limit,deadline,expected",
    [
        (3, 110, 3),
        (3000, 3100, 3000),
        (3600, 2100, 2000),
        (None, 3100, 1800),
        (30, 102.5, 2.5),
    ],
)
def test_minimum_timeout(execution, monkeypatch, limit, deadline, expected):
    request, process, *_ = execution
    if limit is None:
        monkeypatch.delenv("WFC_RUNTIME_SECONDS")
    else:
        monkeypatch.setenv("WFC_RUNTIME_SECONDS", str(limit))
    module.CodexCliExecutor().execute(replace(request, deadline=deadline))
    assert process.call_args.kwargs["timeout"] == expected
