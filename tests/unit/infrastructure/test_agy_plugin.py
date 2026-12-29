"""Unit tests for AgyCLIPlugin, controller factory-map wiring, and Docker volume mount."""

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
from agent_workflow.infrastructure.runtime.agy_plugin import (
    AGY_CLI_VERSION,
    AGY_SUPPORTED_MODELS,
    PLUGIN_EFFORT_ENV,
    PLUGIN_MODEL_ENV,
    PLUGIN_RUNTIME_ENV,
    AgyCLIPlugin,
)
from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime
from agent_workflow.infrastructure.runtime.registry import RuntimeRegistry
from agent_workflow.infrastructure.runtime.sandbox import SandboxManager
from agent_workflow.infrastructure.runtime.worker_config import (
    AGY_AUTH_PURPOSE_LABEL,
    validate_agy_auth_volume,
    validate_config,
)

TRUSTED_IMAGE_ID = "sha256:" + "1" * 64
CODEX_IMAGE_ID = "sha256:" + "2" * 64
GEMINI_IMAGE_ID = "sha256:" + "3" * 64
AGY_IMAGE_ID = "sha256:" + "4" * 64
DISPATCH_ID = "a" * 32
INPUT_SHA = "b" * 40


def _agy_request(
    *,
    model: str = "gemini-4-neon",
    provider: str = "google",
    effort: str | None = None,
) -> RuntimeRequest:
    return RuntimeRequest(
        spec=RuntimeSpec("agy", provider, model, effort),
        role="dev",
        phase="code",
        dispatch_id=DISPATCH_ID,
        input_sha=INPUT_SHA,
        required_capabilities=frozenset({"workspace-write"}),
    )


def _valid_receipt_bytes(
    request: RuntimeRequest,
    *,
    declared_version: str = AGY_CLI_VERSION,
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
    runtime: str = "agy",
    provider: str = "google",
    model: str = "gemini-4-neon",
    effort: str | None = None,
    image_id: str = AGY_IMAGE_ID,
    auth_volume: str = "agent-workflow-agy-auth-dev",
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
        effort=effort,
        codex_auth_volume=auth_volume,
        agent_auth_env=None,
        trusted_git_image_id=TRUSTED_IMAGE_ID,
        agent_runtime_image_id=image_id,
    )


def test_agy_plugin_manifest_plan_and_receipt_with_and_without_effort() -> None:
    plugin = AgyCLIPlugin(AGY_IMAGE_ID)
    assert plugin.default_provider == "google"
    assert plugin.manifest.runtime == "agy"
    assert plugin.manifest.declared_runtime_version == AGY_CLI_VERSION
    assert plugin.manifest.approved_image_id == AGY_IMAGE_ID
    assert plugin.manifest.approved_plan_env == frozenset(
        {PLUGIN_RUNTIME_ENV, PLUGIN_MODEL_ENV, PLUGIN_EFFORT_ENV}
    )
    assert plugin.manifest.capabilities == frozenset(
        {"workspace-read", "workspace-write"}
    )

    registry = RuntimeRegistry((plugin,))

    req_no_effort = _agy_request(model="gemini-3.8-flash-medium", effort=None)
    plan_no_effort = plugin.plan(req_no_effort)
    assert plan_no_effort == RuntimePlan(
        ("code",),
        (
            (PLUGIN_RUNTIME_ENV, "agy"),
            (PLUGIN_MODEL_ENV, "gemini-3.8-flash-medium"),
        ),
    )
    assert registry.plan(req_no_effort) == plan_no_effort
    assert registry.approved_image_id(req_no_effort) == AGY_IMAGE_ID

    req_with_effort = _agy_request(model="gemini-4-neon", effort="high")
    plan_with_effort = plugin.plan(req_with_effort)
    assert plan_with_effort == RuntimePlan(
        ("code",),
        (
            (PLUGIN_RUNTIME_ENV, "agy"),
            (PLUGIN_MODEL_ENV, "gemini-4-neon"),
            (PLUGIN_EFFORT_ENV, "high"),
        ),
    )
    assert registry.plan(req_with_effort) == plan_with_effort

    receipt = _valid_receipt_bytes(req_with_effort)
    result = registry.result(req_with_effort, receipt, observed_image_id=AGY_IMAGE_ID)
    assert result.declared_runtime_version == AGY_CLI_VERSION
    assert result.observed_image_id == AGY_IMAGE_ID
    assert result.exit_code == 0


def test_agy_plugin_rejects_bad_receipts() -> None:
    plugin = AgyCLIPlugin(AGY_IMAGE_ID)
    request = _agy_request(effort="medium")

    with pytest.raises(RuntimeContractError, match="invalid Agy receipt"):
        plugin.result(request, b"not-json")

    with pytest.raises(RuntimeContractError, match="invalid Agy receipt"):
        plugin.result(request, _valid_receipt_bytes(request, dispatch_id="f" * 32))

    with pytest.raises(RuntimeContractError, match="invalid Agy receipt"):
        plugin.result(request, _valid_receipt_bytes(request, input_sha="f" * 40))

    with pytest.raises(RuntimeContractError, match="invalid Agy receipt"):
        plugin.result(request, _valid_receipt_bytes(request, declared_version="0.0.1"))


def test_agy_registry_admission_and_rejection() -> None:
    plugin = AgyCLIPlugin(AGY_IMAGE_ID)
    registry = RuntimeRegistry((plugin,))

    effort_levels = ("low", "medium", "high", "xhigh", "max")
    for model in AGY_SUPPORTED_MODELS:
        suffix = next(
            (level for level in effort_levels if model.endswith(f"-{level}")),
            None,
        )
        for effort in (None, *effort_levels):
            spec = RuntimeSpec("agy", "google", model, effort)
            if suffix is not None and effort is not None and effort != suffix:
                with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
                    registry.validate_selection(
                        spec,
                        role="dev",
                        phase="code",
                        required_capabilities=frozenset({"workspace-write"}),
                    )
            else:
                registry.validate_selection(
                    spec,
                    role="dev",
                    phase="code",
                    required_capabilities=frozenset({"workspace-write"}),
                )

    with pytest.raises(RuntimeAdmissionError, match="contradictory Agy model/effort"):
        plugin.plan(_agy_request(model="gemini-4-argon-high", effort="low"))

    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
        registry.validate_selection(
            RuntimeSpec("agy", "google", "gemini-1.0-unknown", None),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
        registry.validate_selection(
            RuntimeSpec("agy", "openai", "gemini-4-neon", None),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
        registry.validate_selection(
            RuntimeSpec("agy", "google", "gemini-4-neon", "extreme"),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    with pytest.raises(RuntimeAdmissionError, match="approved runtime image ID"):
        RuntimeRegistry((AgyCLIPlugin(None),))


def test_agy_plugin_dynamic_allowed_models() -> None:
    plugin = AgyCLIPlugin(
        AGY_IMAGE_ID,
        allowed_models=("gemini-4-hydrogen", "gemini-4-neon-medium"),
    )
    registry = RuntimeRegistry((plugin,))

    base_request = _agy_request(model="gemini-4-hydrogen", effort="high")
    registry.validate_selection(
        base_request.spec,
        role="dev",
        phase="code",
        required_capabilities=frozenset({"workspace-write"}),
    )
    assert registry.plan(base_request) == RuntimePlan(
        ("code",),
        (
            (PLUGIN_RUNTIME_ENV, "agy"),
            (PLUGIN_MODEL_ENV, "gemini-4-hydrogen"),
            (PLUGIN_EFFORT_ENV, "high"),
        ),
    )

    matching_suffix_req = _agy_request(model="gemini-4-neon-medium", effort="medium")
    registry.validate_selection(
        matching_suffix_req.spec,
        role="dev",
        phase="code",
        required_capabilities=frozenset({"workspace-write"}),
    )

    contradictory_req = _agy_request(model="gemini-4-neon-medium", effort="high")
    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
        registry.validate_selection(
            contradictory_req.spec,
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )
    with pytest.raises(RuntimeAdmissionError, match="contradictory Agy model/effort"):
        plugin.plan(contradictory_req)

    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
        registry.validate_selection(
            RuntimeSpec("agy", "google", "gemini-4-neon", None),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    for bad_models in (
        (),
        ("   ",),
        ("gemini-4-neon-medium", ""),
        (123,),
        "gemini-4-neon-medium",
    ):
        with pytest.raises(RuntimeAdmissionError, match="allowed_models"):
            AgyCLIPlugin(AGY_IMAGE_ID, allowed_models=bad_models)


def test_dispatch_deps_factory_map_registers_codex_gemini_and_agy(
    tmp_path: Path,
) -> None:
    codex_cfg = _worker_settings(
        tmp_path,
        runtime="codex",
        provider="openai",
        model="gpt-5.6-sol",
        image_id=CODEX_IMAGE_ID,
        auth_volume="agent-workflow-codex-auth-dev",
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
                credential="gemini-api-key",
                enabled=True,
            ),
            AgentSettings(
                id="agy-coder",
                runtime="agy",
                provider="google",
                model="gemini-4-neon",
                image=AGY_IMAGE_ID,
                credential="agy-oauth",
                enabled=True,
            ),
        ),
    )
    registry = _build_runtime_registry(codex_cfg, multi_app)
    registry.validate_selection(
        RuntimeSpec("codex", "openai", "gpt-5.6-sol", None),
        role="dev",
        phase="code",
        required_capabilities=frozenset({"workspace-write"}),
    )
    registry.validate_selection(
        RuntimeSpec("gemini", "google", "gemini-2.5-pro", None),
        role="dev",
        phase="code",
        required_capabilities=frozenset({"workspace-write"}),
    )
    registry.validate_selection(
        RuntimeSpec("agy", "google", "gemini-4-neon", "high"),
        role="dev",
        phase="code",
        required_capabilities=frozenset({"workspace-write"}),
    )
    assert registry.approved_image_id(_agy_request()) == AGY_IMAGE_ID


def test_dispatch_deps_wires_yaml_allowed_models_and_default_model_fail_closed(
    tmp_path: Path,
) -> None:
    codex_cfg = _worker_settings(
        tmp_path,
        runtime="codex",
        provider="openai",
        model="gpt-7-preview",
        image_id=CODEX_IMAGE_ID,
        auth_volume="agent-workflow-codex-auth-dev",
    )
    app_config = AppConfig(
        sandbox_state_dir=tmp_path / "sandbox-state",
        agents=(
            AgentSettings(
                id="codex-coder",
                runtime="codex",
                provider="openai",
                default_model="gpt-7-sol",
                allowed_models=("gpt-7-sol", "gpt-7-mini"),
                image=CODEX_IMAGE_ID,
                credential="codex-oauth",
                enabled=True,
            ),
            AgentSettings(
                id="gemini-coder",
                runtime="gemini",
                provider="google",
                default_model="gemini-3.5-pro",
                allowed_models=("gemini-3.5-pro", "gemini-3.5-flash"),
                image=GEMINI_IMAGE_ID,
                credential="gemini-api-key",
                enabled=True,
            ),
            AgentSettings(
                id="agy-coder",
                runtime="agy",
                provider="google",
                default_model="gemini-4-neon-medium",
                allowed_models=("gemini-4-neon-medium", "gemini-4-carbon-high"),
                image=AGY_IMAGE_ID,
                credential="agy-oauth",
                enabled=True,
            ),
            AgentSettings(
                id="agy-disabled",
                runtime="agy",
                provider="google",
                default_model="gemini-disabled-model",
                allowed_models=("gemini-disabled-model",),
                image=AGY_IMAGE_ID,
                credential="agy-oauth",
                enabled=False,
            ),
        ),
    )
    registry = _build_runtime_registry(codex_cfg, app_config)

    for spec in (
        RuntimeSpec("codex", "openai", "gpt-7-sol", None),
        RuntimeSpec("codex", "openai", "gpt-7-mini", None),
        RuntimeSpec("codex", "openai", "gpt-7-preview", None),
        RuntimeSpec("gemini", "google", "gemini-3.5-pro", None),
        RuntimeSpec("gemini", "google", "gemini-3.5-flash", None),
        RuntimeSpec("agy", "google", "gemini-4-neon-medium", "medium"),
        RuntimeSpec("agy", "google", "gemini-4-carbon-high", None),
    ):
        registry.validate_selection(
            spec,
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    for rejected in (
        RuntimeSpec("codex", "openai", "gpt-unlisted", None),
        RuntimeSpec("gemini", "google", "gemini-2.5-pro", None),
        RuntimeSpec("agy", "google", "gemini-4-neon", None),
        RuntimeSpec("agy", "google", "gemini-disabled-model", None),
    ):
        with pytest.raises(RuntimeAdmissionError, match="unsupported runtime"):
            registry.validate_selection(
                rejected,
                role="dev",
                phase="code",
                required_capabilities=frozenset({"workspace-write"}),
            )


def test_worker_config_agy_auth_volume_validation(tmp_path: Path) -> None:
    assert (
        validate_agy_auth_volume("agent-workflow-agy-auth-dev")
        == "agent-workflow-agy-auth-dev"
    )
    assert validate_agy_auth_volume("agent-workflow-agy") == "agent-workflow-agy"

    for bad in (
        None,
        "",
        "other-volume",
        "agent-workflow-agy:ro",
        "agent-workflow-AGY",
        "agent-workflow--bad",
        "agent-workflow-bad-",
        123,
    ):
        with pytest.raises(
            InvalidApplicationRequestError,
            match="approved Agy auth volume name required",
        ):
            validate_agy_auth_volume(bad)

    valid_cfg = _worker_settings(tmp_path, auth_volume="agent-workflow-agy-auth-dev")
    validate_config(valid_cfg)

    bad_cfg = _worker_settings(tmp_path, auth_volume="not-an-approved-volume")
    with pytest.raises(
        InvalidApplicationRequestError,
        match="approved Agy auth volume name required",
    ):
        validate_config(bad_cfg)


def test_docker_runtime_agy_auth_volume_mount_and_metadata_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume_name = "agent-workflow-agy-auth-dev"
    cfg = _worker_settings(
        tmp_path,
        model="gemini-4-neon",
        effort="high",
        auth_volume=volume_name,
    )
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
    request = _agy_request(model="gemini-4-neon", effort="high")
    plan = AgyCLIPlugin(AGY_IMAGE_ID).plan(request)
    receipt_bytes = _valid_receipt_bytes(request)

    captured_run_args: list[list[str]] = []
    volume_labels: dict[str, str] = {AGY_AUTH_PURPOSE_LABEL: "agy"}

    def fake_docker_command(args: list[str]) -> bytes:
        if args == ["docker", "volume", "inspect", volume_name]:
            return json.dumps(
                [
                    {
                        "Name": volume_name,
                        "Driver": "local",
                        "Options": {},
                        "Labels": volume_labels,
                    }
                ]
            ).encode("utf-8")
        if args[:3] == ["docker", "container", "inspect"]:
            return (AGY_IMAGE_ID + "\n").encode("ascii")
        raise AssertionError(f"unexpected docker_command: {args}")

    def fake_run_container(args: list[str], prompt: str, timeout: int) -> bytes:
        captured_run_args.append(args)
        assert timeout > 0
        payload = json.loads(prompt)
        assert payload["spec"]["runtime"] == "agy"
        assert payload["spec"]["effort"] == "high"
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
            AGY_IMAGE_ID,
        )

    assert output == receipt_bytes
    assert observed_image == AGY_IMAGE_ID
    assert len(captured_run_args) == 1
    args = captured_run_args[0]
    assert "--read-only" in args
    assert "--cap-drop=ALL" in args
    assert "10001:10001" in args
    assert f"type=volume,src={volume_name},dst=/home/coder/.gemini" in args
    assert f"{PLUGIN_RUNTIME_ENV}=agy" in args
    assert f"{PLUGIN_MODEL_ENV}=gemini-4-neon" in args
    assert f"{PLUGIN_EFFORT_ENV}=high" in args

    # Fail closed when volume label differs
    runtime.release_engine(DISPATCH_ID)
    volume_labels = {AGY_AUTH_PURPOSE_LABEL: "codex"}
    with pytest.raises(RuntimeAdmissionError, match="Agy auth volume metadata differs"):
        with runtime.bind_engine(DISPATCH_ID):
            runtime.run_code(
                claim,
                tmp_path / "wt",
                plan,
                request,
                "implement feature",
                AGY_IMAGE_ID,
            )

    # Fail closed when volume name is unapproved
    runtime.release_engine(DISPATCH_ID)
    bad_runtime = DockerRuntime(
        _worker_settings(
            tmp_path,
            model="gemini-4-neon",
            effort="high",
            auth_volume="bad-volume",
        ),
        dispatch=dispatch_stub,
        leadership_guard=lambda: True,
        sandbox=mgr,
    )
    with pytest.raises(
        RuntimeAdmissionError, match="approved Agy auth volume name required"
    ):
        with bad_runtime.bind_engine(DISPATCH_ID):
            bad_runtime.run_code(
                claim,
                tmp_path / "wt",
                plan,
                request,
                "implement feature",
                AGY_IMAGE_ID,
            )
