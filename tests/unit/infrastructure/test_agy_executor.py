"""Unit tests for AgyCliExecutor (code & review) and worker CLI Factory Map dispatch."""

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
    WorkerErrorCode,
    encode_request,
)
from agent_workflow.workers.agent_runtime.application.executor_helpers import (
    SafeRuntimeExecutionError,
)
from agent_workflow.workers.agent_runtime.composition import dependencies
from agent_workflow.workers.agent_runtime.infrastructure import agy_executor
from agent_workflow.workers.agent_runtime.infrastructure.agy_executor import (
    PLUGIN_EFFORT_ENV,
    PLUGIN_MODEL_ENV,
    PLUGIN_RUNTIME_ENV,
    AgyCliExecutor,
)
from agent_workflow.workers.agent_runtime.interfaces import cli as worker_cli
from agent_workflow.workers.agent_runtime.interfaces import main as worker_main


def _request(
    *,
    runtime: str = "agy",
    provider: str = "google",
    model: str = "gemini-3-pro",
    effort: str | None = None,
    prompt: str = "implement task safely",
    deadline_offset: float = 120.0,
) -> ExecuteAgentRequest:
    return ExecuteAgentRequest(
        version=WIRE_VERSION,
        dispatch_id="a" * 32,
        input_sha="b" * 40,
        spec=AgentSpec(runtime, provider, model, effort),
        role="dev",
        prompt=prompt,
        deadline=time.time() + deadline_offset,
    )


def _setup_agy_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    model: str = "gemini-3-pro",
    effort: str | None = None,
    create_auth_dir: bool = True,
) -> Path:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    if create_auth_dir:
        (home / ".gemini").mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(PLUGIN_RUNTIME_ENV, "agy")
    monkeypatch.setenv(PLUGIN_MODEL_ENV, model)
    if effort is not None:
        monkeypatch.setenv(PLUGIN_EFFORT_ENV, effort)
    else:
        monkeypatch.delenv(PLUGIN_EFFORT_ENV, raising=False)
    return home


def test_agy_executor_code_success_with_and_without_effort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_agy_env(tmp_path, monkeypatch, model="gemini-3-pro", effort="high")
    monkeypatch.setenv("WFC_RUNTIME_SECONDS", "60")

    captured: dict[str, object] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(agy_executor.subprocess, "run", fake_run)

    req = _request(model="gemini-3-pro", effort="high")
    resp = AgyCliExecutor().execute(req)
    assert resp.exit_code == 0
    assert resp.version == 2
    assert resp.declared_runtime_version == AgyCliExecutor.declared_runtime_version
    assert resp.dispatch_id == req.dispatch_id
    assert captured["cmd"] == [
        "agy",
        "--print",
        req.prompt,
        "--mode",
        "auto",
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
        "--log-file",
        "/tmp/agy.log",
        "--model",
        "gemini-3-pro",
        "--effort",
        "high",
    ]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert "input" not in kwargs
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["cwd"] == "/workspace"
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.PIPE
    assert kwargs["check"] is False
    sub_env = kwargs["env"]
    assert isinstance(sub_env, dict)
    assert sub_env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert sub_env["SSH_TTY"] == "1"

    # Without effort
    _setup_agy_env(tmp_path, monkeypatch, model="gemini-3-flash", effort=None)
    req2 = _request(model="gemini-3-flash", effort=None)
    resp2 = AgyCliExecutor().execute(req2)
    assert resp2.exit_code == 0
    assert captured["cmd"] == [
        "agy",
        "--print",
        req2.prompt,
        "--mode",
        "auto",
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
        "--log-file",
        "/tmp/agy.log",
        "--model",
        "gemini-3-flash",
    ]
    kwargs2 = captured["kwargs"]
    assert isinstance(kwargs2, dict)
    assert "input" not in kwargs2
    assert kwargs2["stdin"] is subprocess.DEVNULL


def test_agy_executor_rejects_bad_selection_plan_mismatch_and_missing_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _setup_agy_env(tmp_path, monkeypatch, model="gemini-3-pro", effort=None)
    executor = AgyCliExecutor()

    with pytest.raises(RuntimeExecutionError, match="unsupported Agy selection"):
        executor.execute(_request(runtime="codex", provider="openai"))

    with pytest.raises(RuntimeExecutionError, match="unsupported Agy selection"):
        executor.execute(_request(provider="openai"))

    monkeypatch.setenv(PLUGIN_RUNTIME_ENV, "gemini")
    with pytest.raises(RuntimeExecutionError, match="runtime differs"):
        executor.execute(_request())

    monkeypatch.setenv(PLUGIN_RUNTIME_ENV, "agy")
    monkeypatch.setenv(PLUGIN_MODEL_ENV, "gemini-2.5-flash")
    with pytest.raises(RuntimeExecutionError, match="model differs"):
        executor.execute(_request(model="gemini-3-pro"))

    monkeypatch.setenv(PLUGIN_MODEL_ENV, "gemini-3-pro")
    monkeypatch.setenv(PLUGIN_EFFORT_ENV, "low")
    with pytest.raises(RuntimeExecutionError, match="effort differs"):
        executor.execute(_request(model="gemini-3-pro", effort="high"))

    # Missing auth dir
    _setup_agy_env(
        tmp_path / "no_auth",
        monkeypatch,
        model="gemini-3-pro",
        effort=None,
        create_auth_dir=False,
    )
    with pytest.raises(RuntimeExecutionError, match="missing agy auth directory"):
        executor.execute(_request())
    assert "missing agy auth directory" in capsys.readouterr().err

    # Expired deadline
    _setup_agy_env(tmp_path, monkeypatch)
    with pytest.raises(RuntimeExecutionError, match="expired deadline"):
        executor.execute(_request(deadline_offset=-5.0))


def test_agy_executor_timeout_and_nonzero_redact_secrets_no_canary_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    canary_bearer = "SuperSecretBearerToken999"
    canary_aiza = "AIzaSyCanaryLeakValue1234567890"
    canary_ya29 = "ya29.a0ARrdaMCanaryOAuthToken"
    canary_prompt = "secret-prompt-canary-value-777"
    _setup_agy_env(tmp_path, monkeypatch)

    def raise_timeout(cmd: list[str], **_kwargs: object) -> object:
        raise subprocess.TimeoutExpired(
            cmd=cmd,
            timeout=10,
            stderr=f"Authorization: Bearer {canary_bearer} key={canary_aiza} {canary_ya29}",
        )

    monkeypatch.setattr(agy_executor.subprocess, "run", raise_timeout)
    with pytest.raises(RuntimeExecutionError) as exc_info:
        AgyCliExecutor().execute(_request(prompt=f"implement {canary_prompt}"))
    err_msg = str(exc_info.value)
    stderr_out = capsys.readouterr().err
    for text in (err_msg, stderr_out):
        assert "Agy execution failed: timed out after 10s" in text
        assert "[REDACTED]" in text
        assert canary_bearer not in text
        assert canary_aiza not in text
        assert canary_ya29 not in text
        assert canary_prompt not in text

    # Review timeout also never leaks exc.cmd (which contains review_prompt & bundle)
    bundle = tmp_path / "timeout_bundle.json"
    canary_bundle = "secret-bundle-canary-888"
    bundle.write_text(json.dumps({"note": canary_bundle}), encoding="utf-8")
    review_executor = AgyCliExecutor()
    with pytest.raises(RuntimeExecutionError) as review_exc_info:
        review_executor.execute_review(
            _request(prompt=f"review {canary_prompt}"), bundle
        )
    review_err_msg = str(review_exc_info.value)
    review_stderr_out = capsys.readouterr().err
    for text in (review_err_msg, review_stderr_out):
        assert "Agy execution failed: timed out after 10s" in text
        assert canary_prompt not in text
        assert canary_bundle not in text
        assert canary_bearer not in text
        assert canary_aiza not in text
        assert canary_ya29 not in text

    long_stderr = ("x" * 700) + f" Bearer {canary_bearer} api_key={canary_aiza}"
    monkeypatch.setattr(
        agy_executor.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(returncode=2, stderr=long_stderr),
    )
    with pytest.raises(RuntimeExecutionError) as exc_info2:
        AgyCliExecutor().execute(_request())
    msg2 = str(exc_info2.value)
    assert "Agy execution failed: exit code 2" in msg2
    assert canary_bearer not in msg2
    assert canary_aiza not in msg2
    assert len(msg2) < 600


@pytest.mark.parametrize(
    ("envelope_key", "as_string", "extra_envelope"),
    [
        ("structured_output", False, {}),
        ("structured_output", False, {"response": ""}),
        ("structured_output", False, {"result": "ignored", "response": "ignored"}),
        ("result", False, {}),
        ("result", True, {}),
        ("response", False, {}),
        ("response", True, {}),
    ],
)
def test_agy_executor_review_uses_mounted_auth_and_validates_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    envelope_key: str,
    as_string: bool,
    extra_envelope: dict[str, str],
) -> None:
    home = _setup_agy_env(tmp_path, monkeypatch)
    auth_dir = home / ".gemini"
    (auth_dir / "nested").mkdir()
    creds_path = auth_dir / "oauth_creds.json"
    creds_path.write_text('{"token":"synthetic"}', encoding="utf-8")
    (auth_dir / "nested" / "state.json").write_text("{}", encoding="utf-8")

    bundle = tmp_path / "review_bundle.json"
    bundle.write_text(json.dumps({"pr": 42, "head_sha": "b" * 40}), encoding="utf-8")

    verdict_dict = {
        "verdict": "APPROVED",
        "summary": "All checks look clean.",
        "findings": [],
        "prior_resolutions": {"F-1": "FIXED"},
        "blocking_count": 0,
        "reviewed_head_sha": "b" * 40,
    }
    envelope = json.dumps(
        {
            **extra_envelope,
            envelope_key: (
                f"```json\n{json.dumps(verdict_dict)}\n```"
                if as_string
                else verdict_dict
            ),
        }
    )
    captured: dict[str, object] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        assert creds_path.read_text(encoding="utf-8") == '{"token":"synthetic"}'
        creds_path.write_text('{"token":"refreshed"}', encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout=envelope, stderr="")

    monkeypatch.setattr(agy_executor.subprocess, "run", fake_run)

    executor = AgyCliExecutor()

    req = _request(model="gemini-3-pro", effort="medium")
    out_json = executor.execute_review(req, bundle)
    assert json.loads(out_json) == verdict_dict

    from agent_workflow.workers.agent_runtime.application.executor_helpers import (
        build_review_prompt,
    )

    expected_review_prompt = build_review_prompt(
        req.prompt, {"pr": 42, "head_sha": "b" * 40}
    )
    cmd = captured["cmd"]
    assert isinstance(cmd, list)
    assert cmd[:12] == [
        "agy",
        "--print",
        expected_review_prompt,
        "--mode",
        "plan",
        "--disable-slash-commands",
        "--log-file",
        "/tmp/agy.log",
        "--model",
        "gemini-3-pro",
        "--output-format",
        "json",
    ]
    assert cmd[12] == "--json-schema"
    schema = json.loads(cmd[13])
    assert set(schema["required"]) == {
        "verdict",
        "summary",
        "findings",
        "prior_resolutions",
        "blocking_count",
        "reviewed_head_sha",
    }
    assert cmd[14:] == ["--effort", "medium"]
    assert "--dangerously-skip-permissions" not in cmd

    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert "input" not in kwargs
    assert kwargs["stdin"] is subprocess.DEVNULL
    sub_env = kwargs["env"]
    assert isinstance(sub_env, dict)
    assert sub_env["HOME"] == str(home)
    assert sub_env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert sub_env["SSH_TTY"] == "1"
    assert creds_path.read_text(encoding="utf-8") == '{"token":"refreshed"}'


def _assert_all_arrays_define_items(node: object, path: str = "$") -> None:
    if isinstance(node, dict):
        if node.get("type") == "array":
            assert isinstance(node.get("items"), dict) and node["items"], (
                f"array schema at {path} must define a non-empty 'items' schema"
            )
        for key, value in node.items():
            _assert_all_arrays_define_items(value, f"{path}.{key}")
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _assert_all_arrays_define_items(item, f"{path}[{idx}]")


def test_agy_executor_review_json_schema_declares_verdict_enum_and_finding_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_agy_env(tmp_path, monkeypatch)
    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"pr": 1}', encoding="utf-8")

    captured_cmd: list[str] = []
    verdict_json = json.dumps(
        {
            "verdict": "APPROVED",
            "summary": "ok",
            "findings": [],
            "blocking_count": 0,
            "reviewed_head_sha": "b" * 40,
        }
    )

    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        captured_cmd.extend(cmd)
        return SimpleNamespace(
            returncode=0, stdout=json.dumps({"result": verdict_json}), stderr=""
        )

    monkeypatch.setattr(agy_executor.subprocess, "run", fake_run)

    executor = AgyCliExecutor()
    executor.execute_review(_request(), bundle)

    schema_idx = captured_cmd.index("--json-schema")
    schema = json.loads(captured_cmd[schema_idx + 1])

    assert schema["type"] == "object"
    assert schema["additionalProperties"] is True
    assert schema["properties"]["verdict"] == {
        "type": "string",
        "enum": ["APPROVED", "CHANGES_REQUESTED", "ESCALATED"],
    }

    assert schema["properties"]["prior_resolutions"] == {
        "type": "object",
        "additionalProperties": {
            "type": "string",
            "enum": ["FIXED", "NOT_FIXED", "PARTIALLY_FIXED", "NOT_VERIFIED"],
        },
    }
    assert "prior_resolutions" in schema["required"]

    findings_schema = schema["properties"]["findings"]
    assert findings_schema["type"] == "array"
    items_schema = findings_schema["items"]
    assert items_schema["type"] == "object"
    assert items_schema["additionalProperties"] is False
    assert items_schema["properties"] == {
        "finding_id": {"type": "string"},
        "severity": {
            "type": "string",
            "enum": ["low", "medium", "high", "critical"],
        },
        "acceptance_criterion": {"type": "string"},
        "file_path": {"type": "string"},
        "line": {"type": "integer", "minimum": 1},
        "description": {"type": "string"},
        "suggested_correction": {"type": "string"},
        "required_verification": {"type": "string"},
    }
    assert items_schema["required"] == [
        "finding_id",
        "severity",
        "acceptance_criterion",
        "file_path",
        "description",
        "suggested_correction",
        "required_verification",
    ]
    assert "line" not in items_schema["required"]
    _assert_all_arrays_define_items(schema)


def test_agy_executor_review_rejects_invalid_bundle_auth_and_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = AgyCliExecutor()

    with pytest.raises(RuntimeExecutionError, match="invalid review bundle"):
        executor.execute_review(_request(), tmp_path / "missing.json")

    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"diff":"ok"}', encoding="utf-8")

    monkeypatch.delenv("HOME", raising=False)
    with pytest.raises(RuntimeExecutionError, match="missing agy auth directory"):
        executor.execute_review(_request(), bundle)

    _setup_agy_env(tmp_path, monkeypatch)
    monkeypatch.setattr(
        agy_executor.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(
            returncode=0, stdout='{"result": "not-json"}', stderr=""
        ),
    )
    with pytest.raises(RuntimeExecutionError, match="non-JSON review result"):
        executor.execute_review(_request(), bundle)


@pytest.mark.parametrize("nested", [False, True])
def test_agy_executor_review_rejects_auth_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nested: bool
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    auth_dir = home / ".gemini"
    target = tmp_path / "other"
    target.mkdir()
    if nested:
        (auth_dir / "nested").mkdir(parents=True)
    link = auth_dir / "nested" / "linked-dir" if nested else auth_dir
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("Windows account lacks permission to create symlinks")

    bundle = tmp_path / "bundle.json"
    bundle.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        agy_executor.subprocess,
        "run",
        lambda *_a, **_k: pytest.fail("must not run Agy"),
    )
    with pytest.raises(RuntimeExecutionError, match="agy auth directory"):
        AgyCliExecutor().execute_review(_request(), bundle)


def test_worker_cli_factory_map_dispatch_and_main_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    called: list[str] = []

    monkeypatch.setitem(
        dependencies.CODE_EXECUTOR_FACTORIES,
        "codex",
        lambda: called.append("codex") or "codex_uc",
    )
    monkeypatch.setitem(
        dependencies.CODE_EXECUTOR_FACTORIES,
        "gemini",
        lambda: called.append("gemini") or "gemini_uc",
    )
    monkeypatch.setitem(
        dependencies.CODE_EXECUTOR_FACTORIES,
        "agy",
        lambda: called.append("agy") or "agy_uc",
    )
    monkeypatch.setattr(
        worker_cli,
        "create_execute_agent",
        lambda executor: f"uc:{executor}",
    )
    monkeypatch.setattr(
        worker_cli,
        "execute_main",
        lambda *, use_case: called.append(f"exec:{use_case}") or 0,
    )

    monkeypatch.setattr(sys, "argv", ["cli", "code"])
    monkeypatch.setenv(PLUGIN_RUNTIME_ENV, "agy")
    assert worker_cli.main() == 0
    assert called == ["agy", "exec:uc:agy_uc"]

    called.clear()
    monkeypatch.setenv(PLUGIN_RUNTIME_ENV, "unknown-runtime")
    assert worker_cli.main() == 1
    assert "unsupported plugin runtime" in capsys.readouterr().err

    # review subcommand dispatches agy via Factory Map and rejects unsupported runtime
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
    monkeypatch.setitem(
        dependencies.REVIEW_EXECUTOR_FACTORIES,
        "agy",
        lambda: SimpleNamespace(execute_review=lambda _req, _bp: verdict_payload),
    )
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    assert (
        worker_cli._run_review(
            stdin=io.StringIO(encode_request(_request(runtime="agy"))),
            stdout=stdout_buf,
            stderr=stderr_buf,
        )
        == 0
    )
    assert json.loads(stdout_buf.getvalue())["verdict"] == "APPROVE"
    assert stderr_buf.getvalue() == ""

    stderr_unsupported = io.StringIO()
    assert (
        worker_cli._run_review(
            stdin=io.StringIO(
                encode_request(
                    _request(
                        runtime="unsupported", provider="openai", model="gpt-5.6-sol"
                    )
                )
            ),
            stdout=io.StringIO(),
            stderr=stderr_unsupported,
        )
        == 1
    )
    assert "unsupported review runtime" in stderr_unsupported.getvalue()

    # main.py preserves SafeRuntimeExecutionError message on stderr
    class _FailingAgyUseCase:
        def execute(self, _req: ExecuteAgentRequest) -> object:
            raise SafeRuntimeExecutionError(
                "Agy execution failed: missing agy auth directory"
            )

    err_out = io.StringIO()
    rc = worker_main.main(
        use_case=_FailingAgyUseCase(),  # type: ignore[arg-type]
        stdin=io.StringIO(encode_request(_request())),
        stdout=io.StringIO(),
        stderr=err_out,
    )
    assert rc == 1
    assert err_out.getvalue() == "Agy execution failed: missing agy auth directory\n"


@pytest.mark.parametrize("prior_resolutions", [None, [], "FIXED", 0, False])
def test_extract_verdict_json_rejects_non_dict_prior_resolutions(
    prior_resolutions: object,
) -> None:
    verdict = {
        "verdict": "APPROVED",
        "summary": "ok",
        "findings": [],
        "prior_resolutions": prior_resolutions,
        "blocking_count": 0,
        "reviewed_head_sha": "b" * 40,
    }
    with pytest.raises(
        RuntimeExecutionError, match="review verdict has invalid field types"
    ):
        agy_executor._extract_verdict_json(json.dumps(verdict))


def test_agy_executor_contract_base_slug_and_rejects_contradictory_suffix_effort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_agy_env(
        tmp_path, monkeypatch, model="gemini-4-hydrogen-low", effort="medium"
    )
    monkeypatch.setattr(
        agy_executor.subprocess,
        "run",
        lambda *_a, **_k: pytest.fail("must not invoke agy on contradictory pair"),
    )
    executor = AgyCliExecutor()
    with pytest.raises(RuntimeExecutionError, match="contradictory Agy model/effort"):
        executor.execute(_request(model="gemini-4-hydrogen-low", effort="medium"))

    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"pr": 1}', encoding="utf-8")
    with pytest.raises(RuntimeExecutionError, match="contradictory Agy model/effort"):
        executor.execute_review(
            _request(model="gemini-4-hydrogen-low", effort="medium"), bundle
        )

    captured_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        captured_cmds.append(cmd)
        verdict = json.dumps(
            {
                "verdict": "APPROVED",
                "summary": "ok",
                "findings": [],
                "prior_resolutions": {},
                "blocking_count": 0,
                "reviewed_head_sha": "b" * 40,
            }
        )
        return SimpleNamespace(
            returncode=0, stdout=json.dumps({"result": verdict}), stderr=""
        )

    monkeypatch.setattr(agy_executor.subprocess, "run", fake_run)

    _setup_agy_env(tmp_path, monkeypatch, model="gemini-4-hydrogen", effort="medium")
    executor.execute(_request(model="gemini-4-hydrogen", effort="medium"))
    assert captured_cmds[-1][-4:] == [
        "--model",
        "gemini-4-hydrogen",
        "--effort",
        "medium",
    ]

    _setup_agy_env(tmp_path, monkeypatch, model="gemini-4-hydrogen", effort=None)
    executor.execute_review(_request(model="gemini-4-hydrogen", effort=None), bundle)
    review_cmd = captured_cmds[-1]
    assert review_cmd[review_cmd.index("--model") + 1] == "gemini-4-hydrogen"
    assert "--effort" not in review_cmd


@pytest.mark.parametrize(
    "diagnostic, code",
    [
        ("fetch failed ECONNRESET", WorkerErrorCode.NETWORK_TRANSIENT),
        ("HTTP 503 service unavailable", WorkerErrorCode.UPSTREAM_UNAVAILABLE),
        ("RESOURCE_EXHAUSTED 429", WorkerErrorCode.RATE_LIMIT),
        ("request timed out", WorkerErrorCode.TIMEOUT),
        ("401 unauthorized; connection reset", WorkerErrorCode.AUTH_ERROR),
        ("model_not_found; fetch failed", WorkerErrorCode.MODEL_NOT_FOUND),
        ("invalid_request_error 503", WorkerErrorCode.INVALID_REQUEST),
        ("unrecognized failure", WorkerErrorCode.UNKNOWN),
    ],
)
@pytest.mark.parametrize("phase", ["code", "review"])
def test_agy_failures_carry_typed_metadata(
    tmp_path, monkeypatch, diagnostic, code, phase
):
    _setup_agy_env(tmp_path, monkeypatch)
    monkeypatch.setattr(
        agy_executor.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stderr=diagnostic),
    )
    executor = AgyCliExecutor()
    with pytest.raises(SafeRuntimeExecutionError) as raised:
        if phase == "code":
            executor.execute(_request())
        else:
            bundle = tmp_path / "bundle.json"
            bundle.write_text("{}")
            executor.execute_review(_request(), bundle)
    assert raised.value.error_code is code
    assert raised.value.retryable is (
        code
        in {
            WorkerErrorCode.NETWORK_TRANSIENT,
            WorkerErrorCode.UPSTREAM_UNAVAILABLE,
            WorkerErrorCode.RATE_LIMIT,
            WorkerErrorCode.TIMEOUT,
        }
    )
