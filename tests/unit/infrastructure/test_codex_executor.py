"""Offline worker execution checks with synthetic auth and a fake process only."""

import io
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_workflow.application.exceptions import RuntimeExecutionError
from agent_workflow.contracts.agent_runtime import (
    AgentSpec,
    ExecuteAgentRequest,
    WorkerErrorCode,
    encode_request,
)
from agent_workflow.workers.agent_runtime.composition.dependencies import (
    create_codex_execute_agent,
    create_codex_executor,
)
from agent_workflow.workers.agent_runtime.infrastructure import codex_executor as module
from agent_workflow.workers.agent_runtime.interfaces import cli as worker_cli


@pytest.fixture
def execution(tmp_path, monkeypatch):
    home, auth = tmp_path / "home", tmp_path / "auth"
    auth.mkdir()
    (auth / "auth.json").write_text("{}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(auth))
    monkeypatch.setenv("WFC_PLUGIN_MODEL", "gpt-6-luna")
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
    assert result.version == 2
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
            try:
                (auth / "auth.json").symlink_to(target)
            except OSError as exc:
                if getattr(exc, "winerror", None) != 1314:
                    raise
                # Keep the rejection guard covered without Windows symlink privilege.
                (auth / "auth.json").write_text("{}")
                original_is_symlink = Path.is_symlink
                monkeypatch.setattr(
                    Path,
                    "is_symlink",
                    lambda path: (
                        path == auth / "auth.json" or original_is_symlink(path)
                    ),
                )
        if failure == "directory":
            (auth / "auth.json").mkdir()
    elif failure == "override":
        monkeypatch.setenv("WFC_PLUGIN_MODEL", "other")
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
        AgentSpec("codex", "openai", "gpt-6-luna", "invalid"),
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


def test_oversized_stderr_is_truncated_preserving_head_and_tail(execution, capsys):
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
        assert " ... " in text
        assert "HEAD_MARKER" in text
        assert "TAIL_MARKER" in text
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


@pytest.fixture
def review(execution, tmp_path):
    request, process, _, _ = execution
    request = replace(request, role="reviewer")
    bundle = tmp_path / "bundle.json"
    bundle.write_text(json.dumps({"task": {"current_head_sha": request.input_sha}}))
    verdict = {
        "verdict": "APPROVED",
        "summary": "All prior findings fixed.",
        "findings": [],
        "prior_resolutions": {"F-1": "FIXED"},
        "blocking_count": 0,
        "reviewed_head_sha": request.input_sha,
    }

    def run(cmd, **kwargs):
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text(
            json.dumps(verdict), encoding="utf-8"
        )
        return SimpleNamespace(returncode=0)

    process.side_effect = run
    return request, process, bundle, verdict


def test_review_factory_dispatch_and_structured_verdict(review, monkeypatch):
    request, process, bundle, verdict = review
    monkeypatch.setenv("WFC_REVIEW_BUNDLE", str(bundle))
    # Reviewer admission comes from the wire request, not the coding-only model env.
    monkeypatch.delenv("WFC_PLUGIN_MODEL")
    output, errors = io.StringIO(), io.StringIO()
    assert (
        worker_cli._run_review(
            stdin=io.StringIO(encode_request(request)), stdout=output, stderr=errors
        )
        == 0
    )
    assert json.loads(output.getvalue()) == verdict
    assert errors.getvalue() == ""
    cmd = process.call_args.args[0]
    kwargs = process.call_args.kwargs
    assert cmd[:2] == ["codex", "exec"]
    assert cmd[cmd.index("--sandbox") + 1] == "read-only"
    assert "--dangerously-bypass-approvals-and-sandbox" not in cmd
    assert cmd[cmd.index("--model") + 1] == request.spec.model
    assert {"--ephemeral", "--ignore-user-config", "--ignore-rules"} <= set(cmd)
    assert cmd[-1] == "-"
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.PIPE
    assert kwargs["timeout"] == 10
    assert kwargs["text"] is True and kwargs["check"] is False
    assert not {"CODEX_API_KEY", "OPENAI_API_KEY"} & kwargs["env"].keys()
    assert request.prompt in kwargs["input"]
    assert "prior_resolutions" in kwargs["input"]
    assert json.loads(bundle.read_text())["task"]["current_head_sha"] in kwargs["input"]
    assert not Path(cmd[cmd.index("--output-last-message") + 1]).exists()
    process.assert_called_once()


@pytest.mark.parametrize(
    "field,value",
    [
        ("verdict", "APPROVE"),
        ("summary", " "),
        ("findings", {}),
        ("prior_resolutions", []),
        ("prior_resolutions", None),
        ("blocking_count", True),
        ("blocking_count", -1),
        ("reviewed_head_sha", "c" * 40),
    ],
)
def test_review_invalid_fields_fail_closed(review, monkeypatch, field, value):
    request, process, bundle, verdict = review
    verdict[field] = value
    monkeypatch.setenv("WFC_REVIEW_BUNDLE", str(bundle))
    output, errors = io.StringIO(), io.StringIO()
    assert (
        worker_cli._run_review(
            stdin=io.StringIO(encode_request(request)), stdout=output, stderr=errors
        )
        == 1
    )
    assert output.getvalue() == ""
    assert "invalid fields" in errors.getvalue()
    process.assert_called_once()


@pytest.mark.parametrize("raw", [None, "", "not-json", "[]", '"text"', "{}"])
def test_review_missing_or_malformed_output(review, raw):
    request, process, bundle, _ = review

    def run(cmd, **kwargs):
        if raw is not None:
            Path(cmd[cmd.index("--output-last-message") + 1]).write_text(raw)
        return SimpleNamespace(returncode=0)

    process.side_effect = run
    with pytest.raises(RuntimeExecutionError):
        create_codex_executor().execute_review(request, bundle)
    process.assert_called_once()


@pytest.mark.parametrize("raw", ["[]", "null", "bad-json"])
def test_review_invalid_bundle_before_process(review, raw):
    request, process, bundle, _ = review
    bundle.write_text(raw)
    with pytest.raises(RuntimeExecutionError):
        create_codex_executor().execute_review(request, bundle)
    process.assert_not_called()


@pytest.mark.parametrize("failure", ["timeout", "nonzero", "boolean", "oserror"])
def test_review_process_failures_no_retry_or_secret_leak(review, capsys, failure):
    request, process, bundle, _ = review
    if failure == "timeout":
        process.side_effect = subprocess.TimeoutExpired(
            ["codex", "secret-prompt-canary"], 10, stderr="Bearer secret-token-123"
        )
    elif failure == "oserror":
        process.side_effect = OSError("secret-path-canary")
    else:
        process.side_effect = None
        process.return_value = SimpleNamespace(
            returncode=2 if failure == "nonzero" else False,
            stderr="Bearer secret-token-123",
        )
    with pytest.raises(RuntimeExecutionError) as error:
        create_codex_executor().execute_review(request, bundle)
    for text in (str(error.value), capsys.readouterr().err):
        assert "canary" not in text
        assert "secret-token-123" not in text
    process.assert_called_once()


@pytest.mark.parametrize("failure", ["auth", "expired", "limit", "bundle", "effort"])
def test_review_preconditions_before_process(review, monkeypatch, failure):
    request, process, bundle, _ = review
    if failure == "auth":
        monkeypatch.delenv("CODEX_HOME")
    elif failure == "expired":
        request = replace(request, deadline=100)
    elif failure == "limit":
        monkeypatch.setenv("WFC_RUNTIME_SECONDS", "invalid")
    elif failure == "bundle":
        bundle.unlink()
    elif failure == "effort":
        request = replace(request, spec=replace(request.spec, effort="invalid"))
    with pytest.raises(RuntimeExecutionError):
        create_codex_executor().execute_review(request, bundle)
    process.assert_not_called()


def test_review_refreshes_mounted_auth_with_private_scratch_home(
    review, tmp_path, monkeypatch
):
    request, process, bundle, _ = review
    mount = tmp_path / "mounted-auth"
    mount.mkdir()
    auth_bytes = b'{"tokens":{"access_token":"synthetic"}}'
    (mount / "auth.json").write_bytes(auth_bytes)
    (mount / "config.toml").write_text("untrusted configuration")
    monkeypatch.setenv("CODEX_HOME", str(mount))
    monkeypatch.delenv("HOME")
    write_verdict = process.side_effect
    homes = []

    def run(cmd, **kwargs):
        # The untrusted bundle must have no tools that can read mounted auth.
        disabled = {
            cmd[index + 1]
            for index, value in enumerate(cmd[:-1])
            if value == "--disable"
        }
        assert disabled == {
            "shell_tool",
            "unified_exec",
            "view_image",
            "code_mode",
            "code_mode_host",
            "multi_agent",
            "apps",
            "plugins",
            "browser_use",
            "computer_use",
        }
        overrides = {
            cmd[index + 1] for index, value in enumerate(cmd[:-1]) if value == "-c"
        }
        assert 'web_search="disabled"' in overrides
        assert 'cli_auth_credentials_store="file"' in overrides
        assert "--ignore-user-config" in cmd
        env = kwargs["env"]
        home = Path(env["HOME"])
        assert Path(kwargs["cwd"]) == home
        codex_home = Path(env["CODEX_HOME"])
        homes.append(home)
        output_path = Path(cmd[cmd.index("--output-last-message") + 1])
        assert home.is_dir() and output_path.parent == home
        assert codex_home == mount and home != mount
        assert not (home / ".codex").exists()
        assert (codex_home / "auth.json").read_bytes() == auth_bytes
        (codex_home / "auth.json").write_text("refreshed synthetic auth")
        return write_verdict(cmd, **kwargs)

    process.side_effect = run
    create_codex_executor().execute_review(request, bundle)
    assert (mount / "auth.json").read_text() == "refreshed synthetic auth"
    assert homes and not homes[0].exists()
    process.assert_called_once()


@pytest.mark.parametrize("target", ["directory", "file"])
def test_review_rejects_symlink_auth_before_process(review, monkeypatch, target):
    request, process, bundle, _ = review
    auth_dir = Path(module.os.environ["CODEX_HOME"])
    linked = auth_dir if target == "directory" else auth_dir / "auth.json"
    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path, "is_symlink", lambda path: path == linked or original_is_symlink(path)
    )
    with pytest.raises(RuntimeExecutionError):
        create_codex_executor().execute_review(request, bundle)
    process.assert_not_called()


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh"])
def test_execute_passes_reasoning_effort_when_env_matches(
    execution, monkeypatch, effort
):
    request, process, *_ = execution
    monkeypatch.setenv("WFC_PLUGIN_EFFORT", effort)
    response = module.CodexCliExecutor().execute(
        replace(request, spec=replace(request.spec, effort=effort))
    )
    assert response.spec.effort == effort
    cmd = process.call_args.args[0]
    assert cmd[-3:] == ["-c", f'model_reasoning_effort="{effort}"', "-"]


@pytest.mark.parametrize(
    "request_effort,env_effort",
    [
        ("high", None),
        ("high", "low"),
        (None, "high"),
    ],
)
def test_execute_rejects_effort_env_mismatch_before_process(
    execution, monkeypatch, request_effort, env_effort
):
    request, process, *_ = execution
    if env_effort is None:
        monkeypatch.delenv("WFC_PLUGIN_EFFORT", raising=False)
    else:
        monkeypatch.setenv("WFC_PLUGIN_EFFORT", env_effort)
    with pytest.raises(RuntimeExecutionError, match="effort differs"):
        module.CodexCliExecutor().execute(
            replace(request, spec=replace(request.spec, effort=request_effort))
        )
    process.assert_not_called()


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh"])
def test_review_passes_reasoning_effort_without_requiring_env(
    review, monkeypatch, effort
):
    request, process, bundle, _ = review
    monkeypatch.delenv("WFC_PLUGIN_EFFORT", raising=False)
    raw = create_codex_executor().execute_review(
        replace(request, spec=replace(request.spec, effort=effort)), bundle
    )
    assert json.loads(raw)["verdict"] == "APPROVED"
    cmd = process.call_args.args[0]
    assert cmd[-5:] == [
        "-c",
        f'model_reasoning_effort="{effort}"',
        "--output-last-message",
        cmd[-2],
        "-",
    ]


@pytest.mark.parametrize(
    "diagnostic, code",
    [
        ("fetch failed", WorkerErrorCode.NETWORK_TRANSIENT),
        ("502 bad gateway", WorkerErrorCode.UPSTREAM_UNAVAILABLE),
        ("rate limit exceeded", WorkerErrorCode.RATE_LIMIT),
        ("timed out", WorkerErrorCode.TIMEOUT),
        ("403 forbidden 503", WorkerErrorCode.AUTH_ERROR),
        ("model_not_found fetch failed", WorkerErrorCode.MODEL_NOT_FOUND),
        ("invalid request 503", WorkerErrorCode.INVALID_REQUEST),
        ("unexpected failure", WorkerErrorCode.UNKNOWN),
    ],
)
def test_codex_failures_carry_typed_metadata(execution, diagnostic, code):
    request, process, *_ = execution
    process.return_value = SimpleNamespace(returncode=1, stderr=diagnostic)
    with pytest.raises(RuntimeExecutionError) as raised:
        create_codex_execute_agent().execute(request)
    assert raised.value.error_code is code
    assert type(raised.value.retryable) is bool
