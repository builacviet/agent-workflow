"""Unit tests for GeminiCLIPlugin, controller multi-runtime wiring, and Docker mount."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workflow.app_config import AppConfig, WorkerSettings, WorkerTaskSettings
from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.runtime.dtos import (
    RuntimePlan,
    RuntimeRequest,
    RuntimeSpec,
)
from agent_workflow.composition.dispatch_deps import _build_runtime_registry
from agent_workflow.contracts.agent_runtime import (
    WIRE_VERSION,
    AgentSpec,
    ExecuteAgentResponse,
    encode_response,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.infrastructure.config.controller_settings import AgentSettings
from agent_workflow.infrastructure.runtime import docker_runtime, sandbox
from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime
from agent_workflow.infrastructure.runtime.gemini_plugin import (
    GEMINI_CLI_VERSION,
    PLUGIN_MODEL_ENV,
    PLUGIN_RUNTIME_ENV,
    GeminiCLIPlugin,
)
from agent_workflow.infrastructure.runtime.registry import RuntimeRegistry
from agent_workflow.infrastructure.runtime.sandbox import SandboxManager
from agent_workflow.infrastructure.runtime.worker_config import (
    validate_config,
    validate_gemini_auth_env,
)

TRUSTED_IMAGE_ID = "sha256:" + "1" * 64
CODEX_IMAGE_ID = "sha256:" + "2" * 64
GEMINI_IMAGE_ID = "sha256:" + "3" * 64
DISPATCH_ID = "a" * 32
INPUT_SHA = "b" * 40


def _gemini_request(
    *,
    model: str = "gemini-2.5-pro",
    provider: str = "google",
    effort: str | None = None,
) -> RuntimeRequest:
    return RuntimeRequest(
        spec=RuntimeSpec("gemini", provider, model, effort),
        role="dev",
        phase="code",
        dispatch_id=DISPATCH_ID,
        input_sha=INPUT_SHA,
        required_capabilities=frozenset({"workspace-write"}),
    )


def _valid_receipt_bytes(
    request: RuntimeRequest,
    *,
    declared_version: str = GEMINI_CLI_VERSION,
    dispatch_id: str | None = None,
    input_sha: str | None = None,
) -> bytes:
    response = ExecuteAgentResponse(
        version=WIRE_VERSION,
        dispatch_id=request.dispatch_id if dispatch_id is None else dispatch_id,
        input_sha=request.input_sha if input_sha is None else input_sha,
        spec=AgentSpec(
            request.spec.runtime,
            request.spec.provider,
            request.spec.model,
            request.spec.effort,
        ),
        declared_runtime_version=declared_version,
        exit_code=0,
    )
    return encode_response(response).encode("utf-8")


def _worker_settings(
    tmp_path: Path,
    *,
    runtime: str = "gemini",
    provider: str = "google",
    model: str = "gemini-2.5-pro",
    image_id: str = GEMINI_IMAGE_ID,
    auth_volume: str = "agent-workflow-codex-auth-dev",
    agent_auth_env: str | None = "GEMINI_API_KEY",
) -> WorkerSettings:
    worktree = tmp_path / "wt"
    worktree.mkdir(exist_ok=True)
    (worktree / ".git").write_text("gitdir: /tmp/git\n", encoding="utf-8")
    pem = tmp_path / "coder.pem"
    pem.write_text("pem", encoding="utf-8")
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    return WorkerSettings(
        repository=REPOSITORY,
        app_id=101,
        installation_id=202,
        pem=str(pem.resolve()),
        app_slug="coder-bot",
        bot_id=303,
        scratch=str(scratch.resolve()),
        tasks={
            "TASK-1": WorkerTaskSettings(
                worktree=str(worktree.resolve()),
                write_paths=("src",),
                handoff_path=".handoff/TASK-1.md",
            )
        },
        runtime=runtime,
        provider=provider,
        model=model,
        effort=None,
        codex_auth_volume=auth_volume,
        agent_auth_env=agent_auth_env,
        trusted_git_image_id=TRUSTED_IMAGE_ID,
        agent_runtime_image_id=image_id,
    )


def test_gemini_plugin_manifest_plan_and_receipt_validation() -> None:
    plugin = GeminiCLIPlugin(GEMINI_IMAGE_ID)
    assert plugin.default_provider == "google"
    assert plugin.manifest.runtime == "gemini"
    assert plugin.manifest.declared_runtime_version == GEMINI_CLI_VERSION
    assert plugin.manifest.approved_image_id == GEMINI_IMAGE_ID
    assert plugin.manifest.approved_plan_env == frozenset(
        {PLUGIN_RUNTIME_ENV, PLUGIN_MODEL_ENV}
    )
    assert plugin.manifest.capabilities == frozenset(
        {"workspace-read", "workspace-write"}
    )

    request = _gemini_request(model="gemini-2.5-flash")
    plan = plugin.plan(request)
    assert plan == RuntimePlan(
        ("code",),
        (
            (PLUGIN_RUNTIME_ENV, "gemini"),
            (PLUGIN_MODEL_ENV, "gemini-2.5-flash"),
        ),
    )

    registry = RuntimeRegistry((plugin,))
    assert registry.plan(request) == plan
    assert registry.approved_image_id(request) == GEMINI_IMAGE_ID

    receipt = _valid_receipt_bytes(request)
    result = registry.result(request, receipt, observed_image_id=GEMINI_IMAGE_ID)
    assert result.declared_runtime_version == GEMINI_CLI_VERSION
    assert result.observed_image_id == GEMINI_IMAGE_ID
    assert result.exit_code == 0


def test_gemini_plugin_rejects_bad_receipts() -> None:
    plugin = GeminiCLIPlugin(GEMINI_IMAGE_ID)
    request = _gemini_request()

    with pytest.raises(RuntimeContractError, match="invalid Gemini receipt"):
        plugin.result(request, b"not-json")

    with pytest.raises(RuntimeContractError, match="invalid Gemini receipt"):
        plugin.result(request, _valid_receipt_bytes(request, dispatch_id="f" * 32))

    with pytest.raises(RuntimeContractError, match="invalid Gemini receipt"):
        plugin.result(request, _valid_receipt_bytes(request, input_sha="f" * 40))

    with pytest.raises(RuntimeContractError, match="invalid Gemini receipt"):
        plugin.result(request, _valid_receipt_bytes(request, declared_version="0.0.1"))


def test_gemini_registry_admission_and_rejection() -> None:
    registry = RuntimeRegistry((GeminiCLIPlugin(GEMINI_IMAGE_ID),))

    for model in ("gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite"):
        registry.validate_selection(
            RuntimeSpec("gemini", "google", model, None),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
        registry.validate_selection(
            RuntimeSpec("gemini", "google", "gemini-1.0-unknown", None),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
        registry.validate_selection(
            RuntimeSpec("gemini", "openai", "gemini-2.5-pro", None),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
        registry.validate_selection(
            RuntimeSpec("gemini", "google", "gemini-2.5-pro", "high"),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    with pytest.raises(RuntimeAdmissionError, match="approved runtime image ID"):
        RuntimeRegistry((GeminiCLIPlugin(None),))


def test_gemini_plugin_dynamic_allowed_models() -> None:
    plugin = GeminiCLIPlugin(GEMINI_IMAGE_ID, allowed_models=("gemini-3.5-pro",))
    registry = RuntimeRegistry((plugin,))

    request = _gemini_request(model="gemini-3.5-pro")
    registry.validate_selection(
        request.spec,
        role="dev",
        phase="code",
        required_capabilities=frozenset({"workspace-write"}),
    )
    assert registry.plan(request) == RuntimePlan(
        ("code",),
        (
            (PLUGIN_RUNTIME_ENV, "gemini"),
            (PLUGIN_MODEL_ENV, "gemini-3.5-pro"),
        ),
    )

    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
        registry.validate_selection(
            RuntimeSpec("gemini", "google", "gemini-2.5-pro", None),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    for bad_models in ((), ("   ",), ("gemini-3.5-pro", ""), (123,), "gemini-3.5-pro"):
        with pytest.raises(RuntimeAdmissionError, match="allowed_models"):
            GeminiCLIPlugin(GEMINI_IMAGE_ID, allowed_models=bad_models)


def test_dispatch_deps_registers_codex_only_and_multi_runtime(tmp_path: Path) -> None:
    codex_cfg = _worker_settings(
        tmp_path,
        runtime="codex",
        provider="openai",
        model="gpt-5.6-sol",
        image_id=CODEX_IMAGE_ID,
        auth_volume="agent-workflow-codex-auth-dev",
    )
    codex_only_app = AppConfig(
        sandbox_state_dir=tmp_path / "sandbox-state",
        agents=(),
    )
    codex_only_registry = _build_runtime_registry(codex_cfg, codex_only_app)
    codex_only_registry.validate_selection(
        RuntimeSpec("codex", "openai", "gpt-5.6-sol", None),
        role="dev",
        phase="code",
        required_capabilities=frozenset({"workspace-write"}),
    )
    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
        codex_only_registry.validate_selection(
            RuntimeSpec("gemini", "google", "gemini-2.5-pro", None),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    multi_app = AppConfig(
        sandbox_state_dir=tmp_path / "sandbox-state",
        agents=(
            AgentSettings(
                id="gemini-coder",
                runtime="gemini",
                provider="google",
                model="gemini-2.5-pro",
                image=GEMINI_IMAGE_ID,
                identity_ref="coder-bot",
                credential="gemini-oauth",
                enabled=True,
            ),
        ),
    )
    multi_registry = _build_runtime_registry(codex_cfg, multi_app)
    multi_registry.validate_selection(
        RuntimeSpec("codex", "openai", "gpt-5.6-sol", None),
        role="dev",
        phase="code",
        required_capabilities=frozenset({"workspace-write"}),
    )
    multi_registry.validate_selection(
        RuntimeSpec("gemini", "google", "gemini-2.5-pro", None),
        role="dev",
        phase="code",
        required_capabilities=frozenset({"workspace-write"}),
    )
    assert multi_registry.approved_image_id(_gemini_request()) == GEMINI_IMAGE_ID


def test_worker_config_gemini_auth_env_validation(tmp_path: Path) -> None:
    assert validate_gemini_auth_env("GEMINI_API_KEY") == "GEMINI_API_KEY"

    for bad in (
        None,
        "",
        "GOOGLE_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY=AIzaSySecret",
        "gemini_api_key",
        123,
    ):
        with pytest.raises(
            InvalidApplicationRequestError,
            match="approved Gemini API key env required",
        ):
            validate_gemini_auth_env(bad)

    valid_cfg = _worker_settings(tmp_path)
    validate_config(valid_cfg)

    bad_cfg = _worker_settings(tmp_path, agent_auth_env="GOOGLE_API_KEY")
    with pytest.raises(
        InvalidApplicationRequestError, match="approved Gemini API key env required"
    ):
        validate_config(bad_cfg)

    missing_cfg = _worker_settings(tmp_path, agent_auth_env=None)
    with pytest.raises(
        InvalidApplicationRequestError, match="approved Gemini API key env required"
    ):
        validate_config(missing_cfg)


def test_docker_runtime_gemini_api_key_env_passthrough(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_canary = "AIzaSyCanarySecretNeverInDockerArgv12345"
    monkeypatch.setenv("GEMINI_API_KEY", secret_canary)

    cfg = _worker_settings(tmp_path, agent_auth_env="GEMINI_API_KEY")
    state_dir = tmp_path / "sandbox-state"
    state_dir.mkdir()
    mgr = SandboxManager(state_dir)
    dispatch_stub = SimpleNamespace(
        is_pre_launch=lambda _did: False,
        retire_pre_launch=lambda _did: None,
    )
    runtime = DockerRuntime(
        cfg,
        dispatch=dispatch_stub,
        leadership_guard=lambda: True,
        sandbox=mgr,
    )
    claim = DispatchClaim(
        dispatch_id=DISPATCH_ID,
        task_id="TASK-1",
        round_number=1,
        input_sha=INPUT_SHA,
        deadline=time.time() + 300,
        identity=DispatchIdentity(101, 202, "coder-bot", 303),
    )
    request = _gemini_request()
    plan = GeminiCLIPlugin(GEMINI_IMAGE_ID).plan(request)
    receipt_bytes = _valid_receipt_bytes(request)

    captured_run_args: list[list[str]] = []

    def fake_docker_command(args: list[str]) -> bytes:
        if args[:3] == ["docker", "container", "inspect"]:
            return (GEMINI_IMAGE_ID + "\n").encode("ascii")
        raise AssertionError(f"unexpected docker_command: {args}")

    def fake_run_container(args: list[str], prompt: str, timeout: int) -> bytes:
        captured_run_args.append(args)
        assert timeout > 0
        assert json.loads(prompt)["spec"]["runtime"] == "gemini"
        return receipt_bytes

    monkeypatch.setattr(
        docker_runtime, "_selected_host", lambda: "unix:///var/run/docker.sock"
    )
    monkeypatch.setattr(docker_runtime, "_require_engine", lambda: "daemon-12345678")
    monkeypatch.setattr(docker_runtime, "_assert_selected_host", lambda _h: None)
    monkeypatch.setattr(docker_runtime, "_assert_daemon", lambda _d: None)
    monkeypatch.setattr(sandbox, "_local_image", lambda img, builtin_worker=False: img)
    monkeypatch.setattr(sandbox, "docker_command", fake_docker_command)
    monkeypatch.setattr(sandbox, "run_container", fake_run_container)

    with runtime.bind_engine(DISPATCH_ID):
        output, observed_image = runtime.run_code(
            claim,
            tmp_path / "wt",
            plan,
            request,
            "implement feature",
            GEMINI_IMAGE_ID,
        )

    assert output == receipt_bytes
    assert observed_image == GEMINI_IMAGE_ID
    assert len(captured_run_args) == 1
    args = captured_run_args[0]
    assert "--read-only" in args
    assert "--cap-drop=ALL" in args
    assert any("no-new-privileges" in a for a in args)
    assert "10001:10001" in args
    assert any(a.startswith("/home/coder:rw,nosuid,nodev") for a in args)
    assert not any(".gemini" in a for a in args)
    assert f"{PLUGIN_RUNTIME_ENV}=gemini" in args
    assert f"{PLUGIN_MODEL_ENV}=gemini-2.5-pro" in args
    env_pairs = [(args[i], args[i + 1]) for i in range(len(args) - 1)]
    assert ("--env", "GEMINI_API_KEY") in env_pairs
    assert all(secret_canary not in a for a in args)

    # Fail closed when GEMINI_API_KEY is missing from process environment
    runtime.release_engine(DISPATCH_ID)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(
        RuntimeAdmissionError, match="missing required Gemini API key env"
    ):
        with runtime.bind_engine(DISPATCH_ID):
            runtime.run_code(
                claim,
                tmp_path / "wt",
                plan,
                request,
                "implement feature",
                GEMINI_IMAGE_ID,
            )

    # Fail closed when GEMINI_API_KEY is blank
    runtime.release_engine(DISPATCH_ID)
    monkeypatch.setenv("GEMINI_API_KEY", "   ")
    with pytest.raises(
        RuntimeAdmissionError, match="missing required Gemini API key env"
    ):
        with runtime.bind_engine(DISPATCH_ID):
            runtime.run_code(
                claim,
                tmp_path / "wt",
                plan,
                request,
                "implement feature",
                GEMINI_IMAGE_ID,
            )

    # Fail closed when agent_auth_env is unapproved
    runtime.release_engine(DISPATCH_ID)
    monkeypatch.setenv("GEMINI_API_KEY", secret_canary)
    bad_runtime = DockerRuntime(
        _worker_settings(tmp_path, agent_auth_env="UNAPPROVED_KEY"),
        dispatch=dispatch_stub,
        leadership_guard=lambda: True,
        sandbox=mgr,
    )
    with pytest.raises(
        RuntimeAdmissionError, match="approved Gemini API key env required"
    ):
        with bad_runtime.bind_engine(DISPATCH_ID):
            bad_runtime.run_code(
                claim,
                tmp_path / "wt",
                plan,
                request,
                "implement feature",
                GEMINI_IMAGE_ID,
            )
