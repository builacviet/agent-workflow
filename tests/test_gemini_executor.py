"""Unit tests for GeminiCliExecutor (code & review) and worker CLI dispatch."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workflow.application.exceptions import RuntimeExecutionError
from agent_workflow.contracts.agent_runtime import (
    WIRE_VERSION,
    AgentSpec,
    ExecuteAgentRequest,
    encode_request,
)
from agent_workflow.workers.agent_runtime.infrastructure import gemini_executor
from agent_workflow.workers.agent_runtime.infrastructure.gemini_executor import (
    GEMINI_MODEL_ENV,
    GeminiCliExecutor,
)
from agent_workflow.workers.agent_runtime.interfaces import cli as worker_cli
from agent_workflow.workers.agent_runtime.interfaces import main as worker_main


def _request(
    *,
    runtime: str = "gemini",
    provider: str = "google",
    model: str = "gemini-2.5-pro",
    effort: str | None = None,
    deadline_offset: float = 120.0,
) -> ExecuteAgentRequest:
    return ExecuteAgentRequest(
        version=WIRE_VERSION,
        dispatch_id="a" * 32,
        input_sha="b" * 40,
        spec=AgentSpec(runtime, provider, model, effort),
        role="dev",
        prompt="implement task safely",
        deadline=time.time() + deadline_offset,
    )


def _setup_oauth_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    gemini_dir = home / ".gemini"
    gemini_dir.mkdir(parents=True)
    (gemini_dir / "oauth_creds.json").write_text(
        '{"access_token":"ok"}', encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(GEMINI_MODEL_ENV, "gemini-2.5-pro")
    return home


def test_gemini_executor_code_success_and_strips_api_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_oauth_home(tmp_path, monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyCanarySecretKey1234567890")
    monkeypatch.setenv("GOOGLE_API_KEY", "AIzaSyAnotherCanaryKey1234567890")
    monkeypatch.setenv("WFC_RUNTIME_SECONDS", "60")

    captured: dict[str, object] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(gemini_executor.subprocess, "run", fake_run)

    req = _request()
    resp = GeminiCliExecutor().execute(req)
    assert resp.exit_code == 0
    assert resp.declared_runtime_version == GeminiCliExecutor.declared_runtime_version
    assert resp.dispatch_id == req.dispatch_id
    assert captured["cmd"] == [
        "gemini",
        "--model",
        "gemini-2.5-pro",
        "--yolo",
        "-p",
        "-",
    ]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["input"] == "implement task safely"
    assert kwargs["cwd"] == "/workspace"
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.PIPE
    assert kwargs["check"] is False
    sub_env = kwargs["env"]
    assert isinstance(sub_env, dict)
    assert "GEMINI_API_KEY" not in sub_env
    assert "GOOGLE_API_KEY" not in sub_env


def test_gemini_executor_rejects_bad_selection_and_model_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_oauth_home(tmp_path, monkeypatch)
    executor = GeminiCliExecutor()

    with pytest.raises(RuntimeExecutionError, match="unsupported Gemini selection"):
        executor.execute(_request(runtime="codex", provider="openai"))

    with pytest.raises(RuntimeExecutionError, match="unsupported Gemini selection"):
        executor.execute(_request(provider="openai"))

    with pytest.raises(RuntimeExecutionError, match="unsupported Gemini selection"):
        executor.execute(_request(effort="high"))

    monkeypatch.setenv(GEMINI_MODEL_ENV, "gemini-2.5-flash")
    with pytest.raises(RuntimeExecutionError, match="model differs"):
        executor.execute(_request(model="gemini-2.5-pro"))


def test_gemini_executor_missing_and_symlink_oauth_and_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(GEMINI_MODEL_ENV, "gemini-2.5-pro")

    with pytest.raises(RuntimeExecutionError, match="missing OAuth credentials"):
        GeminiCliExecutor().execute(_request())
    assert "missing OAuth credentials" in capsys.readouterr().err

    gemini_dir = home / ".gemini"
    gemini_dir.mkdir()
    oauth_file = gemini_dir / "oauth_creds.json"
    oauth_file.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == oauth_file)
    with pytest.raises(RuntimeExecutionError, match="missing OAuth credentials"):
        GeminiCliExecutor().execute(_request())

    monkeypatch.undo()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(GEMINI_MODEL_ENV, "gemini-2.5-pro")
    with pytest.raises(RuntimeExecutionError, match="expired deadline"):
        GeminiCliExecutor().execute(_request(deadline_offset=-5.0))


def test_gemini_executor_timeout_and_nonzero_redact_secrets_no_canary_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _setup_oauth_home(tmp_path, monkeypatch)
    canary_bearer = "SuperSecretBearerToken999"
    canary_aiza = "AIzaSyCanaryLeakValue1234567890"
    canary_ya29 = "ya29.a0ARrdaMCanaryOAuthToken"
    canary_cmd = "secret-cmd-arg-canary"

    def raise_timeout(*_args: object, **_kwargs: object) -> object:
        raise subprocess.TimeoutExpired(
            cmd=["gemini", canary_cmd],
            timeout=10,
            stderr=f"Authorization: Bearer {canary_bearer} key={canary_aiza} {canary_ya29}",
        )

    monkeypatch.setattr(gemini_executor.subprocess, "run", raise_timeout)
    with pytest.raises(RuntimeExecutionError) as exc_info:
        GeminiCliExecutor().execute(_request())
    err_msg = str(exc_info.value)
    stderr_out = capsys.readouterr().err
    for text in (err_msg, stderr_out):
        assert "timed out after 10s" in text
        assert "[REDACTED]" in text
        assert canary_bearer not in text
        assert canary_aiza not in text
        assert canary_ya29 not in text
        assert canary_cmd not in text

    long_stderr = ("x" * 700) + f" Bearer {canary_bearer} api_key={canary_aiza}"
    monkeypatch.setattr(
        gemini_executor.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(returncode=2, stderr=long_stderr),
    )
    with pytest.raises(RuntimeExecutionError) as exc_info2:
        GeminiCliExecutor().execute(_request())
    msg2 = str(exc_info2.value)
    assert "exit code 2" in msg2
    assert canary_bearer not in msg2
    assert canary_aiza not in msg2
    assert len(msg2) < 600


def test_gemini_executor_review_copies_readonly_auth_and_extracts_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readonly_dir = tmp_path / "run_agent_auth"
    readonly_dir.mkdir()
    (readonly_dir / "oauth_creds.json").write_text('{"token":"ro"}', encoding="utf-8")
    (readonly_dir / "google_accounts.json").write_text(
        '{"active":"a@b"}', encoding="utf-8"
    )
    (readonly_dir / "settings.json").write_text('{"theme":"dark"}', encoding="utf-8")
    tmp_home = tmp_path / "tmp_home"
    tmp_home.mkdir()

    bundle = tmp_path / "review_bundle.json"
    bundle.write_text(json.dumps({"pr": 42, "head_sha": "b" * 40}), encoding="utf-8")

    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyForbiddenApiKey1234567890")
    monkeypatch.setenv("GOOGLE_API_KEY", "AIzaSyForbiddenApiKey0987654321")

    verdict_dict = {
        "verdict": "APPROVE",
        "summary": "All checks look clean.",
        "findings": [],
        "blocking_count": 0,
        "reviewed_head_sha": "b" * 40,
    }
    envelope = json.dumps({"response": f"```json\n{json.dumps(verdict_dict)}\n```"})
    captured: dict[str, object] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout=envelope, stderr="")

    monkeypatch.setattr(gemini_executor.subprocess, "run", fake_run)

    executor = GeminiCliExecutor()
    executor._readonly_auth_dir = readonly_dir
    executor._tmp_home = tmp_home

    out_json = executor.execute_review(_request(), bundle)
    assert json.loads(out_json) == verdict_dict
    assert captured["cmd"] == [
        "gemini",
        "--model",
        "gemini-2.5-pro",
        "--output-format",
        "json",
        "-p",
        "-",
    ]
    assert "--yolo" not in captured["cmd"]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    sub_env = kwargs["env"]
    assert isinstance(sub_env, dict)
    assert sub_env["HOME"] == str(tmp_home)
    assert "GEMINI_API_KEY" not in sub_env
    assert "GOOGLE_API_KEY" not in sub_env
    assert (tmp_home / ".gemini" / "oauth_creds.json").read_text(
        encoding="utf-8"
    ) == '{"token":"ro"}'
    assert (tmp_home / ".gemini" / "google_accounts.json").is_file()
    assert (tmp_home / ".gemini" / "settings.json").is_file()


def test_gemini_executor_review_rejects_invalid_verdict_and_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_oauth_home(tmp_path, monkeypatch)
    executor = GeminiCliExecutor()
    executor._readonly_auth_dir = tmp_path / "nonexistent_ro"

    with pytest.raises(RuntimeExecutionError, match="invalid review bundle"):
        executor.execute_review(_request(), tmp_path / "missing.json")

    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"diff":"ok"}', encoding="utf-8")
    monkeypatch.setattr(
        gemini_executor.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(
            returncode=0, stdout='{"response": "not-json"}', stderr=""
        ),
    )
    with pytest.raises(RuntimeExecutionError, match="non-JSON review response"):
        executor.execute_review(_request(), bundle)


def test_worker_cli_code_and_review_dispatch_and_main_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []

    monkeypatch.setattr(
        worker_cli,
        "create_gemini_execute_agent",
        lambda: called.append("gemini") or "gemini_uc",
    )
    monkeypatch.setattr(
        worker_cli,
        "create_codex_execute_agent",
        lambda: called.append("codex") or "codex_uc",
    )
    monkeypatch.setattr(
        worker_cli,
        "execute_main",
        lambda *, use_case: called.append(f"exec:{use_case}") or 0,
    )

    monkeypatch.setattr(sys, "argv", ["cli", "code"])
    monkeypatch.setenv(GEMINI_MODEL_ENV, "gemini-2.5-pro")
    assert worker_cli.main() == 0
    assert called == ["gemini", "exec:gemini_uc"]

    called.clear()
    monkeypatch.delenv(GEMINI_MODEL_ENV, raising=False)
    assert worker_cli.main() == 0
    assert called == ["codex", "exec:codex_uc"]

    # review subcommand
    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"pr":1}', encoding="utf-8")
    monkeypatch.setenv("WFC_REVIEW_BUNDLE", str(bundle))
    verdict_payload = json.dumps(
        {
            "verdict": "APPROVE",
            "summary": "ok",
            "findings": [],
            "blocking_count": 0,
            "reviewed_head_sha": "b" * 40,
        }
    )
    monkeypatch.setattr(
        worker_cli,
        "create_gemini_executor",
        lambda: SimpleNamespace(execute_review=lambda _req, _bp: verdict_payload),
    )
    stdin_buf = io.StringIO(encode_request(_request()))
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    assert (
        worker_cli._run_review(stdin=stdin_buf, stdout=stdout_buf, stderr=stderr_buf)
        == 0
    )
    assert json.loads(stdout_buf.getvalue())["verdict"] == "APPROVE"
    assert stderr_buf.getvalue() == ""

    # main.py preserves sanitized RuntimeExecutionError message on stderr
    class _FailingUseCase:
        def execute(self, _req: ExecuteAgentRequest) -> object:
            raise RuntimeExecutionError(
                "Gemini execution failed: missing OAuth credentials"
            )

    err_out = io.StringIO()
    rc = worker_main.main(
        use_case=_FailingUseCase(),  # type: ignore[arg-type]
        stdin=io.StringIO(encode_request(_request())),
        stdout=io.StringIO(),
        stderr=err_out,
    )
    assert rc == 1
    assert err_out.getvalue() == "Gemini execution failed: missing OAuth credentials\n"

    class _UnexpectedUseCase:
        def execute(self, _req: ExecuteAgentRequest) -> object:
            raise ValueError("internal boom")

    err_out2 = io.StringIO()
    rc2 = worker_main.main(
        use_case=_UnexpectedUseCase(),  # type: ignore[arg-type]
        stdin=io.StringIO(encode_request(_request())),
        stdout=io.StringIO(),
        stderr=err_out2,
    )
    assert rc2 == 1
    assert err_out2.getvalue() == "agent runtime failed\n"
