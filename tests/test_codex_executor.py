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
            "--dangerously-bypass-approvals-and-sandbox",
            "--model",
            "gpt-6-luna",
            "-",
        ],
    )
    assert kwargs["input"] == request.prompt
    assert kwargs["cwd"] == "/workspace"
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.PIPE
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


def test_nonzero_exit_logs_sanitized_stderr_and_keeps_stdout_clean(execution, capsys):
    request, process, *_ = execution
    process.return_value = SimpleNamespace(
        returncode=2,
        stderr="error: auth failed with Bearer secret-token-123 and sk-proj-abcdef123456\n",
    )
    with pytest.raises(RuntimeExecutionError) as error:
        module.CodexCliExecutor().execute(request)
    captured = capsys.readouterr()
    assert captured.out == ""
    for text in (captured.err, str(error.value)):
        assert "exit code 2" in text
        assert "auth failed" in text
        assert "[REDACTED]" in text
        assert "secret-token-123" not in text
        assert "sk-proj-abcdef123456" not in text


def test_timeout_logs_duration_and_stderr_without_leaking_cmd(execution, capsys):
    request, process, *_ = execution
    process.side_effect = subprocess.TimeoutExpired(
        cmd=["codex", "secret-canary"],
        timeout=10,
        stderr="waiting on model response\n",
    )
    with pytest.raises(RuntimeExecutionError) as error:
        module.CodexCliExecutor().execute(request)
    captured = capsys.readouterr()
    assert captured.out == ""
    for text in (captured.err, str(error.value)):
        assert "timed out after 10s" in text
        assert "waiting on model response" in text
        assert "canary" not in text


def test_missing_auth_logs_reason_to_stderr(execution, capsys):
    request, _, auth, _ = execution
    (auth / "auth.json").unlink()
    with pytest.raises(RuntimeExecutionError) as error:
        module.CodexCliExecutor().execute(request)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "missing device login" in captured.err
    assert "missing device login" in str(error.value)


def test_oversized_stderr_is_truncated_to_bounded_tail(execution, capsys):
    request, process, *_ = execution
    process.return_value = SimpleNamespace(
        returncode=1,
        stderr="HEAD_MARKER " + ("x" * 900) + " TAIL_MARKER",
    )
    with pytest.raises(RuntimeExecutionError) as error:
        module.CodexCliExecutor().execute(request)
    captured = capsys.readouterr()
    assert captured.out == ""
    for text in (captured.err, str(error.value)):
        assert "exit code 1" in text
        assert "..." in text
        assert "TAIL_MARKER" in text
        assert "HEAD_MARKER" not in text
        assert len(text) < 600


def test_unexpected_oserror_logs_type_without_secret_details(execution, capsys):
    request, process, *_ = execution
    process.side_effect = OSError("secret-canary-path")
    with pytest.raises(RuntimeExecutionError) as error:
        module.CodexCliExecutor().execute(request)
    captured = capsys.readouterr()
    assert captured.out == ""
    for text in (captured.err, str(error.value)):
        assert "unexpected OSError" in text
        assert "canary" not in text
