"""Offline image closure, fixed dispatch and independent pin evidence."""

import ast
import importlib
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest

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
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.infrastructure.config.controller_settings import (
    AgentSettings,
    CredentialSettings,
)
from agent_workflow.infrastructure.runtime import docker_runtime, sandbox
from agent_workflow.infrastructure.runtime.codex_plugin import CodexCLIPlugin
from agent_workflow.infrastructure.runtime.registry import RuntimeRegistry
from agent_workflow.infrastructure.runtime.worker_config import validate_image_ids
from tests.unit.infrastructure.test_worker_config import worker_settings

ROOT = Path(__file__).resolve().parents[3]
TRUSTED = "sha256:" + "1" * 64
RUNTIME = "sha256:" + "2" * 64
PINS = {"trusted_git_image_id": TRUSTED, "agent_runtime_image_id": RUNTIME}


def _copy_dockerfile_closure(worker: str, target: Path) -> tuple[str, set[str]]:
    """Copy a worker Dockerfile's exact COPY closure into target and return (recipe, modules)."""
    recipe = (ROOT / f"docker/{worker}.Dockerfile").read_text()
    copied = set()
    for line in recipe.splitlines():
        if not line.startswith("COPY "):
            continue
        *sources, destination = line.split()[1:]
        destination = target / destination.removeprefix("/opt/worker-src/")
        destination.mkdir(parents=True, exist_ok=True)
        for source in sources:
            source = ROOT / source
            if source.is_dir():
                shutil.copytree(source, destination, dirs_exist_ok=True)
            else:
                shutil.copyfile(source, destination / source.name)
    for path in target.rglob("*.py"):
        relative = path.relative_to(target).with_suffix("")
        parts = relative.parts[:-1] if relative.name == "__init__" else relative.parts
        copied.add(".".join(parts))
        ast.parse(path.read_text())
    return recipe, copied


@pytest.mark.parametrize(
    "worker", ["trusted-git", "agy-runtime", "codex-runtime", "gemini-runtime"]
)
def test_copy_import_closure_is_independent(worker, tmp_path):
    """Import every packaged module using only the exact Docker COPY closure."""
    target = tmp_path / "image"
    recipe, copied = _copy_dockerfile_closure(worker, target)
    forbidden = (
        "agent_workflow.workers.agent_runtime"
        if worker == "trusted-git"
        else "agent_workflow.workers.trusted_git"
    )
    assert not any(forbidden in name for name in copied)
    assert not any("database" in name or "controller" in name for name in copied)
    expected = (
        "agent_workflow.workers.trusted_git.cli"
        if worker == "trusted-git"
        else "agent_workflow.workers.agent_runtime.interfaces.cli"
    )
    assert (
        f'ENTRYPOINT ["python{"3" if worker == "trusted-git" else ""}", "-m", "{expected}"]'
        in recipe
    )
    script = (
        "import sys, importlib; sys.path.insert(0, sys.argv[1]); "
        "[importlib.import_module(m) for m in sys.argv[2:]]; "
        "assert not any('database' in m or 'controller' in m for m in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, str(target), *sorted(copied)],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert "USER 10001:10001" in recipe and "WORKDIR /workspace" in recipe
    assert "COPY src " not in recipe
    if worker == "trusted-git":
        assert "npm install" not in recipe and "/usr/local/bin/node" in recipe
        assert "pytest" not in recipe and "codex" not in recipe.casefold()
    else:
        if worker == "codex-runtime":
            assert "ARG CODEX_VERSION=0.161.0" in recipe
        elif worker == "gemini-runtime":
            assert "ARG GEMINI_CLI_VERSION=" in recipe
        elif worker == "agy-runtime":
            assert "agy --version" in recipe
        assert "'pytest>=8,<10' 'mcp==1.30.0'" in recipe


def test_retired_image_and_router_are_absent():
    assert not (ROOT / "docker/coder.Dockerfile").exists()
    assert not (ROOT / "docker/coder_entry.py").exists()
    source = (
        ROOT / "src/agent_workflow/infrastructure/runtime/docker_runtime.py"
    ).read_text()
    assert "CodexCLIPlugin(" not in source
    composition = (ROOT / "src/agent_workflow/composition/dispatch_deps.py").read_text()
    assert composition.count("CodexCLIPlugin(") == 1
    assert "CodexCLIPlugin(config.agent_runtime_image_id)" in composition


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"trusted_git_image_id": None},
        {"agent_runtime_image_id": "tag:latest"},
        {"agent_runtime_image_id": TRUSTED},
        {"agent_runtime_image_id": "sha256:" + "A" * 64},
        {"trusted_git_image_id": "sha256:" + "1" * 63},
        {"image": "old:tag"},
    ],
)
def test_pin_config_fails_closed(change):
    config = PINS | change if change else {"image": "old:tag"}
    with pytest.raises(InvalidApplicationRequestError):
        validate_image_ids(worker_settings(config))


def test_registry_requires_builtin_pin_and_composition_injects_it():
    with pytest.raises(RuntimeAdmissionError, match="image ID required"):
        RuntimeRegistry((CodexCLIPlugin(),))
    plugin = CodexCLIPlugin(RUNTIME)
    registry = RuntimeRegistry((plugin,))
    request = RuntimeRequest(
        RuntimeSpec("codex", "openai", "gpt-6-luna"), "dev", "code", "a" * 32, "b" * 40
    )
    assert registry.approved_image_id(request) == RUNTIME
    assert plugin.manifest.approved_image_id == RUNTIME


@pytest.fixture
def host(tmp_path, monkeypatch):
    manager = sandbox.SandboxManager(tmp_path / "fences")
    monkeypatch.setattr(docker_runtime, "validate_sandbox_state_dir", lambda path: path)
    monkeypatch.setattr(manager, "recovery_engine", lambda _: ("synthetic", "daemon"))
    monkeypatch.setattr(docker_runtime, "_assert_selected_host", lambda _: None)
    monkeypatch.setattr(docker_runtime, "_assert_daemon", lambda _: None)
    local = Mock(side_effect=lambda image, **_: image)
    monkeypatch.setattr(sandbox, "_local_image", local)
    commands = []

    def command(args):
        commands.append(args)
        if args[:3] == ["docker", "volume", "inspect"]:
            return json.dumps(
                [{"Name": args[-1], "Driver": "local", "Options": None}]
            ).encode()
        if args[:3] == ["docker", "container", "inspect"]:
            return (
                TRUSTED if args[-1].endswith(("prepare", "publish")) else RUNTIME
            ).encode()
        return b""

    monkeypatch.setattr(sandbox, "docker_command", command)
    launch = Mock(return_value=b"receipt")
    monkeypatch.setattr(sandbox, "run_container", launch)
    pem = tmp_path / "app.pem"
    pem.write_text("synthetic")
    config = PINS | {
        "model": "gpt-6-luna",
        "app_id": 1,
        "installation_id": 2,
        "app_slug": "fixture-app",
        "bot_id": 123,
        "pem": str(pem),
        "codex_auth_volume": "techlead-review-poc_codex_auth",
    }
    runtime = docker_runtime.DockerRuntime(
        worker_settings(config),
        dispatch=Mock(),
        leadership_guard=lambda: True,
        sandbox=manager,
    )
    claim = DispatchClaim(
        "a" * 32,
        "TASK",
        "b" * 40,
        time.time() + 2400,
        0,
        DispatchIdentity(1, 2, "fixture-app", 123),
    )
    return runtime, claim, launch, local, commands


@pytest.mark.parametrize("mode", ["prepare", "publish", "code", "test", "probe"])
def test_fixed_stage_routing_and_bounds(host, tmp_path, mode):
    runtime, claim, launch, local, commands = host
    plan = RuntimePlan(
        ("code",),
        (("WFC_PLUGIN_RUNTIME", "codex"), ("WFC_PLUGIN_MODEL", "gpt-6-luna")),
    )
    runtime._docker_bound(
        claim,
        tmp_path,
        mode,
        json.dumps(
            {
                key: getattr(runtime.config, key)
                for key in ("app_id", "installation_id", "app_slug", "bot_id")
            }
        ),
        plan if mode == "code" else None,
    )
    args, _, seconds = launch.call_args.args
    pin = TRUSTED if mode in {"prepare", "publish"} else RUNTIME
    local.assert_called_once_with(pin, builtin_worker=True)
    assert args[-2:] == [pin, mode]
    assert "--pull=never" in args
    assert 1800 < seconds <= 2400
    text = " ".join(args)
    assert ("coder-app.pem,readonly" in text) == (mode in {"prepare", "publish"})
    assert ("src=techlead-review-poc_codex_auth" in text) == (mode == "code")
    assert ("--network=none" in args) == (mode in {"test", "probe"})
    assert "seccomp=" not in text
    assert commands[-1][-1] == f"my-wfc-{claim.dispatch_id}-{mode}"


@pytest.mark.parametrize(
    "fault", ["missing", "wrong-local", "wrong-container", "daemon", "unknown-mode"]
)
def test_reject_image_and_engine_evidence(host, tmp_path, monkeypatch, fault):
    runtime, claim, launch, local, commands = host
    if fault == "missing":
        local.side_effect = RuntimeAdmissionError("image missing")
    elif fault == "wrong-local":
        local.side_effect = lambda *_, **__: TRUSTED
    elif fault == "wrong-container":
        monkeypatch.setattr(sandbox, "docker_command", lambda _: TRUSTED.encode())
    elif fault == "daemon":
        monkeypatch.setattr(
            docker_runtime,
            "_assert_daemon",
            Mock(side_effect=RuntimeAdmissionError("daemon changed")),
        )
    with pytest.raises((RuntimeAdmissionError, RuntimeContractError)):
        runtime._docker_bound(
            claim,
            tmp_path,
            "arbitrary" if fault == "unknown-mode" else "test",
            "",
            None,
        )
    assert launch.call_count == (1 if fault == "wrong-container" else 0)
    if fault != "wrong-container":
        assert commands == []


@pytest.mark.parametrize(
    "worker,mode",
    [
        ("trusted_git.cli", "prepare"),
        ("trusted_git.cli", "publish"),
        ("agent_runtime.interfaces.cli", "test"),
        ("agent_runtime.interfaces.cli", "probe"),
    ],
)
def test_fixed_cli_timeout_and_exact_command(monkeypatch, tmp_path, worker, mode):
    cli = importlib.import_module("agent_workflow.workers." + worker)
    monkeypatch.setattr(sys, "argv", ["entry", mode])
    if worker == "agent_runtime.interfaces.cli" and mode == "test":
        monkeypatch.setattr(
            sys, "stdin", StringIO('{"targets":["tests/test_fixture.py"]}')
        )
    monkeypatch.setenv("WFC_RUNTIME_SECONDS", "2401")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    run = Mock(side_effect=subprocess.TimeoutExpired("fixed", 2401))
    monkeypatch.setattr(cli.subprocess, "run", run)
    assert cli.main() == 124
    args = run.call_args.args[0]
    assert run.call_args.kwargs["timeout"] == 2401
    if worker == "trusted_git.cli":
        assert args == [
            sys.executable,
            "-m",
            "agent_workflow.workers.trusted_git.main",
            mode,
        ]
    elif mode == "test":
        assert args == [
            "python",
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "--disable-warnings",
            "--maxfail=10",
            "--",
            "tests/test_fixture.py",
        ]
    else:
        assert args[:7] == [
            "codex",
            "-c",
            'sandbox_mode="workspace-write"',
            "sandbox",
            "--",
            "python",
            "-c",
        ]


@pytest.mark.parametrize(
    "worker,mode",
    [
        ("trusted_git.cli", "code"),
        ("agent_runtime.interfaces.cli", "publish"),
        ("agent_runtime.interfaces.cli", "shell"),
    ],
)
def test_cli_rejects_other_commands(monkeypatch, worker, mode):
    cli = importlib.import_module("agent_workflow.workers." + worker)
    monkeypatch.setattr(sys, "argv", ["entry", mode])
    run = Mock()
    monkeypatch.setattr(cli.subprocess, "run", run)
    with pytest.raises(SystemExit):
        cli.main()
    run.assert_not_called()


@pytest.mark.parametrize(
    "environment",
    [
        ["CODEX_HOME=/home/coder/.codex", "NODE_VERSION=22.0", "YARN_VERSION=1.0"],
        ["OPENAI_API_KEY=synthetic"],
        ["UNAPPROVED=value"],
    ],
)
def test_builtin_image_env_allowance_does_not_expand_custom_policy(
    monkeypatch, environment
):
    metadata = [{"Id": RUNTIME, "Os": "linux", "Config": {"Env": environment}}]
    monkeypatch.setattr(sandbox, "_docker", lambda _: json.dumps(metadata).encode())
    with pytest.raises(RuntimeAdmissionError):
        sandbox._local_image(RUNTIME)
    if environment[0].startswith("CODEX_HOME="):
        assert sandbox._local_image(RUNTIME, builtin_worker=True) == RUNTIME
        metadata[0]["Config"]["Volumes"] = {"/secret": {}}
    with pytest.raises(RuntimeAdmissionError):
        sandbox._local_image(RUNTIME, builtin_worker=True)


@pytest.mark.parametrize("mode", ["prepare", "publish", "code"])
def test_missing_image_rejected_before_sensitive_mount_access(host, tmp_path, mode):
    runtime, claim, launch, local, commands = host
    local.side_effect = RuntimeAdmissionError("image missing")
    # Invalid paths/volume would fail if credential preparation were entered.
    runtime.config = runtime.config.model_copy(update={"pem": "/missing/synthetic.pem"})
    runtime.config = runtime.config.model_copy(
        update={"codex_auth_volume": "unapproved"}
    )
    with pytest.raises(RuntimeAdmissionError, match="image missing"):
        runtime._docker_bound(claim, tmp_path, mode, "", None)
    assert commands == []
    launch.assert_not_called()


@pytest.mark.parametrize("pin", [None, TRUSTED])
def test_builtin_manifest_pin_must_match_config_before_code(host, tmp_path, pin):
    runtime, claim, launch, _, commands = host
    request = RuntimeRequest(
        RuntimeSpec("codex", "openai", "gpt-6-luna"),
        "dev",
        "code",
        claim.dispatch_id,
        claim.input_sha,
    )
    plan = RuntimePlan(
        ("code",),
        (("WFC_PLUGIN_RUNTIME", "codex"), ("WFC_PLUGIN_MODEL", "gpt-6-luna")),
    )
    with pytest.raises(RuntimeAdmissionError, match="differs from approved pin"):
        runtime.validate_image(pin)
    with pytest.raises(RuntimeContractError, match="differs from admission"):
        runtime.run_code(claim, tmp_path, plan, request, "opaque", pin)
    launch.assert_not_called()
    assert commands == []


def test_typed_code_deadline_can_exceed_1800_seconds(host, tmp_path, monkeypatch):
    from agent_workflow.contracts.agent_runtime import decode_request

    runtime, claim, _, _, _ = host
    request = RuntimeRequest(
        RuntimeSpec("codex", "openai", "gpt-6-luna"),
        "dev",
        "code",
        claim.dispatch_id,
        claim.input_sha,
    )
    plan = RuntimePlan(
        ("code",),
        (("WFC_PLUGIN_RUNTIME", "codex"), ("WFC_PLUGIN_MODEL", "gpt-6-luna")),
    )
    run = Mock(return_value=b"typed receipt")
    monkeypatch.setattr(runtime, "run_stage", run)
    output, image = runtime.run_code(claim, tmp_path, plan, request, "opaque", RUNTIME)
    assert output == b"typed receipt" and image == RUNTIME
    decoded = decode_request(run.call_args.args[3])
    assert time.time() + 1800 < decoded.deadline <= claim.deadline
    assert decoded.prompt == "opaque"


@pytest.mark.parametrize(
    "command,env",
    [(("shell",), ()), (("code",), (("WFC_PLUGIN_MODEL", "other"),)), (("code",), ())],
)
def test_builtin_plan_rejected_at_fixed_stage_boundary(host, tmp_path, command, env):
    runtime, claim, launch, _, commands = host
    with pytest.raises(RuntimeContractError, match="plan differs from admission"):
        runtime._docker_bound(claim, tmp_path, "code", "", RuntimePlan(command, env))
    assert commands == []
    launch.assert_not_called()


@pytest.mark.parametrize("mode", ["test", "probe"])
def test_custom_runtime_selection_retains_fixed_test_probe_image(host, tmp_path, mode):
    runtime, claim, launch, _, _ = host
    runtime.config = runtime.config.model_copy(update={"runtime": "custom"})
    runtime._fixture_runtime_image = "custom:approved"
    runtime._docker_bound(claim, tmp_path, mode, "", None)
    args = launch.call_args.args[0]
    assert args[-2:] == [RUNTIME, mode]
    assert "--network=none" in args


@pytest.mark.parametrize(
    "name", ["techlead-review-poc_codex_auth", "agent-workflow-codex-auth-owner"]
)
@pytest.mark.parametrize(
    "fault", [None, "name", "driver", "options", "purpose", "ambiguous", "malformed"]
)
def test_code_requires_exact_existing_credential_metadata(
    host, tmp_path, monkeypatch, name, fault
):
    runtime, claim, launch, _, _ = host
    runtime.config = runtime.config.model_copy(update={"codex_auth_volume": name})
    metadata = {
        "Name": name,
        "Driver": "local",
        "Options": None,
        "Labels": {"org.agent-workflow.credential": "codex"},
    }
    if fault == "name":
        metadata["Name"] = "foreign"
    if fault == "driver":
        metadata["Driver"] = "nfs"
    if fault == "options":
        metadata["Options"] = {"device": "/host"}
    if fault == "purpose":
        metadata["Labels"] = None
    rows = [metadata, metadata] if fault == "ambiguous" else [metadata]
    calls = []

    def command(args):
        calls.append(args)
        if args[:3] == ["docker", "volume", "inspect"]:
            return b"invalid" if fault == "malformed" else json.dumps(rows).encode()
        return RUNTIME.encode()

    monkeypatch.setattr(sandbox, "docker_command", command)
    plan = RuntimePlan(
        ("code",),
        (("WFC_PLUGIN_RUNTIME", "codex"), ("WFC_PLUGIN_MODEL", "gpt-6-luna")),
    )
    valid = (
        fault is None or fault == "purpose" and name == "techlead-review-poc_codex_auth"
    )
    if valid:
        runtime._docker_bound(claim, tmp_path, "code", "", plan)
        assert (
            f"type=volume,src={name},dst=/home/coder/.codex" in launch.call_args.args[0]
        )
    else:
        with pytest.raises(RuntimeAdmissionError, match="metadata"):
            runtime._docker_bound(claim, tmp_path, "code", "", plan)
        launch.assert_not_called()
    assert calls[0] == ["docker", "volume", "inspect", name]
    assert all("create" not in call for call in calls)


@pytest.mark.parametrize(
    "name", [None, 12, "foreign", "/path", "agent-workflow-codex-auth-a,readonly"]
)
def test_invalid_volume_name_rejected_before_inspect_or_launch(host, tmp_path, name):
    runtime, claim, launch, _, commands = host
    runtime.config = runtime.config.model_copy(update={"codex_auth_volume": name})
    with pytest.raises(RuntimeAdmissionError, match="volume name"):
        runtime._docker_bound(
            claim,
            tmp_path,
            "code",
            "",
            RuntimePlan(
                ("code",),
                (("WFC_PLUGIN_RUNTIME", "codex"), ("WFC_PLUGIN_MODEL", "gpt-6-luna")),
            ),
        )
    assert commands == []
    launch.assert_not_called()


@pytest.fixture
def coder_catalog():
    agents = tuple(
        AgentSettings(
            id=name,
            runtime="codex",
            provider="openai",
            model="gpt-6-luna",
            image=RUNTIME,
            credential=f"{name}-auth",
        )
        for name in ("alpha", "beta")
    )
    credentials = tuple(
        CredentialSettings(
            id=agent.credential,
            kind="agent-auth",
            purpose="codex-auth",
            volume=f"agent-workflow-codex-auth-{agent.id}",
        )
        for agent in agents
    )
    return agents, credentials


@pytest.mark.parametrize("reverse_catalog", [False, True])
def test_code_uses_exact_agent_credentials_and_preserves_fallback(
    host, tmp_path, monkeypatch, coder_catalog, reverse_catalog
):
    default_runtime, claim, launch, _, _ = host
    config = default_runtime.config
    agents, credentials = coder_catalog
    if reverse_catalog:
        agents = agents[::-1]
        credentials = credentials[::-1]
    runtime = docker_runtime.DockerRuntime(
        config,
        dispatch=default_runtime.dispatch,
        leadership_guard=lambda: True,
        sandbox=default_runtime.sandbox,
        allowed_agents=agents,
        credentials=credentials,
    )

    def command(args):
        if args[:3] == ["docker", "volume", "inspect"]:
            return json.dumps(
                [
                    {
                        "Name": args[-1],
                        "Driver": "local",
                        "Labels": {"org.agent-workflow.credential": "codex"},
                    }
                ]
            ).encode()
        assert args[:3] == ["docker", "container", "inspect"]
        return RUNTIME.encode()

    monkeypatch.setattr(sandbox, "docker_command", command)
    with sandbox._bind_host("unix:///var/run/docker.sock"):
        for agent_id, volume in (
            ("beta", "agent-workflow-codex-auth-beta"),
            ("alpha", "agent-workflow-codex-auth-alpha"),
            (None, config.codex_auth_volume),
        ):
            request = RuntimeRequest(
                RuntimeSpec("codex", "openai", "gpt-6-luna", agent_id=agent_id),
                "dev",
                "code",
                claim.dispatch_id,
                claim.input_sha,
            )
            plan = CodexCLIPlugin(RUNTIME).plan(request)
            runtime.run_code(claim, tmp_path, plan, request, "opaque", RUNTIME)
            args = launch.call_args.args[0]
            assert [arg for arg in args if arg.startswith("type=volume,")] == [
                f"type=volume,src={volume},dst=/home/coder/.codex"
            ]
    assert launch.call_count == 3
    assert runtime.config is config
    assert config.codex_auth_volume == "techlead-review-poc_codex_auth"


def test_code_rejects_default_image_for_selected_agent_with_different_pin(
    host, tmp_path, monkeypatch, coder_catalog
):
    default_runtime, claim, launch, local_image, _ = host
    (alpha, beta), credentials = coder_catalog
    beta = beta.model_copy(update={"image": "sha256:" + "3" * 64})
    runtime = docker_runtime.DockerRuntime(
        default_runtime.config,
        dispatch=default_runtime.dispatch,
        leadership_guard=lambda: True,
        sandbox=default_runtime.sandbox,
        allowed_agents=(alpha, beta),
        credentials=credentials,
    )
    inspect = Mock(
        side_effect=[
            json.dumps(
                [
                    {
                        "Name": credentials[1].volume,
                        "Driver": "local",
                        "Labels": {"org.agent-workflow.credential": "codex"},
                    }
                ]
            ).encode(),
            alpha.image.encode(),
        ]
    )
    monkeypatch.setattr(sandbox, "docker_command", inspect)
    request = RuntimeRequest(
        RuntimeSpec("codex", "openai", "gpt-6-luna", agent_id=beta.id),
        "dev",
        "code",
        claim.dispatch_id,
        claim.input_sha,
    )
    plan = CodexCLIPlugin(alpha.image).plan(request)

    with sandbox._bind_host("unix:///var/run/docker.sock"):
        with pytest.raises(
            RuntimeContractError, match="image differs from selected agent"
        ):
            runtime.run_code(claim, tmp_path, plan, request, "opaque", alpha.image)

    local_image.assert_not_called()
    inspect.assert_not_called()
    launch.assert_not_called()


@pytest.mark.parametrize(
    "fault",
    [
        "unknown",
        "disabled",
        "runtime",
        "provider",
        "model",
        "missing-credential",
        "wrong-kind",
        "invalid-volume",
    ],
)
def test_code_rejects_invalid_selected_agent_before_launch(
    host, tmp_path, coder_catalog, fault
):
    default_runtime, claim, launch, _, commands = host
    (alpha, beta), (alpha_auth, beta_auth) = coder_catalog
    agent_id = beta.id
    expected_error = RuntimeContractError
    message = "runtime request differs from claim or config"
    if fault == "unknown":
        agent_id = "unknown"
    elif fault == "disabled":
        beta = beta.model_copy(update={"enabled": False})
    elif fault == "runtime":
        beta = beta.model_copy(update={"runtime": "agy"})
    elif fault == "provider":
        beta = beta.model_copy(update={"provider": "google"})
    elif fault == "model":
        beta = beta.model_copy(update={"model": "other"})
    else:
        expected_error = RuntimeAdmissionError
        message = "configured agent-auth credential"
        if fault == "missing-credential":
            beta = beta.model_copy(update={"credential": "missing-auth"})
        elif fault == "wrong-kind":
            beta_auth = CredentialSettings(
                id=beta_auth.id, kind="github-app", env="FIXTURE_KEY_FILE"
            )
        else:
            beta_auth = beta_auth.model_copy(
                update={"volume": "agent-workflow-foreign"}
            )
            message = "approved Codex auth volume name required"

    runtime = docker_runtime.DockerRuntime(
        default_runtime.config,
        dispatch=default_runtime.dispatch,
        leadership_guard=lambda: True,
        sandbox=default_runtime.sandbox,
        allowed_agents=(alpha, beta),
        credentials=(alpha_auth, beta_auth),
    )
    request = RuntimeRequest(
        RuntimeSpec("codex", "openai", "gpt-6-luna", agent_id=agent_id),
        "dev",
        "code",
        claim.dispatch_id,
        claim.input_sha,
    )
    plan = CodexCLIPlugin(RUNTIME).plan(request)
    with sandbox._bind_host("unix:///var/run/docker.sock"):
        with pytest.raises(expected_error, match=message):
            runtime.run_code(claim, tmp_path, plan, request, "opaque", RUNTIME)
        launch.assert_not_called()
        assert commands == []

        legacy_request = replace(request, spec=replace(request.spec, agent_id=None))
        runtime.run_code(claim, tmp_path, plan, legacy_request, "opaque", RUNTIME)
    launch.assert_called_once()
    assert commands[0] == [
        "docker",
        "volume",
        "inspect",
        default_runtime.config.codex_auth_volume,
    ]


def test_validate_image_allows_enabled_builtin_agent_pins_and_fails_closed(
    host, coder_catalog
):
    default_runtime, _, _, _, _ = host
    (alpha, beta), credentials = coder_catalog
    agy_pin = "sha256:" + "3" * 64
    gemini_pin = "sha256:" + "4" * 64
    disabled_pin = "sha256:" + "5" * 64
    custom_pin = "sha256:" + "6" * 64
    agents = (
        alpha.model_copy(
            update={"runtime": "agy", "provider": "google", "image": agy_pin}
        ),
        beta.model_copy(
            update={"runtime": "gemini", "provider": "google", "image": gemini_pin}
        ),
        alpha.model_copy(
            update={
                "id": "disabled-agy",
                "runtime": "agy",
                "provider": "google",
                "image": disabled_pin,
                "enabled": False,
            }
        ),
        alpha.model_copy(
            update={
                "id": "custom-agent",
                "runtime": "custom",
                "provider": "custom",
                "image": custom_pin,
            }
        ),
        alpha.model_copy(
            update={
                "id": "trusted-collision",
                "runtime": "agy",
                "provider": "google",
                "image": TRUSTED,
            }
        ),
        AgentSettings.model_construct(
            id="invalid-digest",
            runtime="agy",
            provider="google",
            model="gpt-6-luna",
            enabled=True,
            image="tag:latest",
            credential=alpha.credential,
        ),
    )
    runtime = docker_runtime.DockerRuntime(
        default_runtime.config,
        dispatch=default_runtime.dispatch,
        leadership_guard=lambda: True,
        sandbox=default_runtime.sandbox,
        allowed_agents=agents,
        credentials=credentials,
    )

    runtime.validate_image(RUNTIME)
    runtime.validate_image(agy_pin)
    runtime.validate_image(gemini_pin)

    for rejected in (
        None,
        "",
        "tag:latest",
        "sha256:" + "A" * 64,
        TRUSTED,
        disabled_pin,
        custom_pin,
        "sha256:" + "7" * 64,
    ):
        with pytest.raises(
            RuntimeAdmissionError, match="built-in image differs from approved pin"
        ):
            runtime.validate_image(rejected)


def test_host_fixture_bypasses_sandbox_state_dir_fs_check(
    tmp_path, monkeypatch, request
):
    from agent_workflow import sandbox_state_paths

    monkeypatch.setattr(
        sandbox_state_paths,
        "validate_sandbox_state_dir",
        Mock(
            side_effect=ValueError(
                "WFC_SANDBOX_STATE_DIR must be a safe, durable local directory"
            )
        ),
    )
    runtime, _, _, _, _ = request.getfixturevalue("host")
    assert runtime.sandbox._fence_dir == tmp_path / "fences"


def test_codex_plugin_and_docker_runtime_effort_support(host, tmp_path):
    from agent_workflow.infrastructure.runtime.codex_plugin import (
        CODEX_SUPPORTED_EFFORTS,
    )

    assert CODEX_SUPPORTED_EFFORTS == (None, "low", "medium", "high", "xhigh")

    default_plugin = CodexCLIPlugin(RUNTIME)
    custom_plugin = CodexCLIPlugin(RUNTIME, allowed_models=["gpt-6-luna"])
    for plugin in (default_plugin, custom_plugin):
        assert "WFC_PLUGIN_EFFORT" in plugin.manifest.approved_plan_env
        for effort in CODEX_SUPPORTED_EFFORTS:
            assert ("openai", "gpt-6-luna", effort) in (
                plugin.manifest.supported_combinations
            )

    runtime, claim, launch, _, _ = host
    registry = RuntimeRegistry((default_plugin,))

    none_req = RuntimeRequest(
        RuntimeSpec("codex", "openai", "gpt-6-luna", None),
        "dev",
        "code",
        claim.dispatch_id,
        claim.input_sha,
    )
    none_plan = default_plugin.plan(none_req)
    assert none_plan == RuntimePlan(
        ("code",),
        (("WFC_PLUGIN_RUNTIME", "codex"), ("WFC_PLUGIN_MODEL", "gpt-6-luna")),
    )
    assert (
        docker_runtime._BUILTIN_RUNTIMES["codex"].expected_plan("gpt-6-luna", None)
        == none_plan
    )

    for effort in ("low", "medium", "high", "xhigh"):
        req = replace(none_req, spec=replace(none_req.spec, effort=effort))
        admitted_plan = registry.plan(req)
        assert admitted_plan == RuntimePlan(
            ("code",),
            (
                ("WFC_PLUGIN_RUNTIME", "codex"),
                ("WFC_PLUGIN_MODEL", "gpt-6-luna"),
                ("WFC_PLUGIN_EFFORT", effort),
            ),
        )
        assert (
            docker_runtime._BUILTIN_RUNTIMES["codex"].expected_plan(
                "gpt-6-luna", effort
            )
            == admitted_plan
        )

    bad_req = replace(none_req, spec=replace(none_req.spec, effort="invalid"))
    with pytest.raises(RuntimeAdmissionError):
        registry.plan(bad_req)

    xhigh_runtime = docker_runtime.DockerRuntime(
        runtime.config.model_copy(update={"effort": "xhigh"}),
        dispatch=runtime.dispatch,
        leadership_guard=lambda: True,
        sandbox=runtime.sandbox,
    )
    xhigh_req = replace(none_req, spec=replace(none_req.spec, effort="xhigh"))
    xhigh_plan = default_plugin.plan(xhigh_req)
    with sandbox._bind_host("unix:///var/run/docker.sock"):
        with pytest.raises(
            RuntimeContractError, match="built-in Codex plan differs from admission"
        ):
            xhigh_runtime.run_code(
                claim, tmp_path, none_plan, xhigh_req, "opaque", RUNTIME
            )
        launch.assert_not_called()
        xhigh_runtime.run_code(
            claim, tmp_path, xhigh_plan, xhigh_req, "opaque", RUNTIME
        )
    launch.assert_called_once()
    assert "WFC_PLUGIN_EFFORT=xhigh" in launch.call_args.args[0]


def test_conftest_allows_only_tmp_path_on_linux_tmpfs(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import conftest as tests_conftest

    from agent_workflow import sandbox_state_paths

    fake_tmp = Path("/tmp/pytest-of-coder/test-0")
    monkeypatch.setattr(sys, "platform", "linux")
    fake_request = SimpleNamespace(
        path=Path(__file__),
        fixturenames=("tmp_path",),
        getfixturevalue=lambda name: fake_tmp,
    )
    tests_conftest._allow_tmp_path_on_linux_tmpfs.__wrapped__(fake_request, monkeypatch)

    mountinfo = f"1 1 0:1 / {fake_tmp.as_posix()} rw - tmpfs tmpfs rw\n"
    assert (
        sandbox_state_paths._linux_mount_type(fake_tmp / "fences", mountinfo) == "ext4"
    )

    outside = Path("/tmp/outside-tmp-path")
    outside_mountinfo = "1 1 0:1 / /tmp rw - tmpfs tmpfs rw\n"
    assert sandbox_state_paths._linux_mount_type(outside, outside_mountinfo) == "tmpfs"


def test_conftest_skips_universal_sandbox_tests(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import conftest as tests_conftest

    from agent_workflow import sandbox_state_paths

    orig = sandbox_state_paths._linux_mount_type
    monkeypatch.setattr(sys, "platform", "linux")
    fake_request = SimpleNamespace(
        path=Path("tests/test_universal_sandbox.py"),
        fixturenames=("tmp_path",),
        getfixturevalue=lambda name: tmp_path,
    )
    tests_conftest._allow_tmp_path_on_linux_tmpfs.__wrapped__(fake_request, monkeypatch)
    assert sandbox_state_paths._linux_mount_type is orig


def test_conftest_prepends_repo_src_to_pythonpath():
    import os

    import conftest as tests_conftest

    expected_src = str(ROOT / "src")
    env = {"PYTHONPATH": "/opt/worker-src"}

    tests_conftest.prepend_repo_src_to_pythonpath(environ=env)
    assert env["PYTHONPATH"] == f"{expected_src}{os.pathsep}/opt/worker-src"


@pytest.mark.parametrize("worker", ["agy-runtime", "codex-runtime", "gemini-runtime"])
def test_worker_dockerfiles_install_testenv_runtime_deps(worker):
    """Verify all three worker Dockerfiles install psycopg[binary], alembic, and PyJWT[crypto] in /opt/testenv."""
    recipe = (ROOT / f"docker/{worker}.Dockerfile").read_text(encoding="utf-8")
    pip_lines = [
        line for line in recipe.splitlines() if "/opt/testenv/bin/pip install" in line
    ]
    assert len(pip_lines) == 1
    pip_line = pip_lines[0]
    for dep in (
        "pytest>=8,<10",
        "PyYAML>=6.0.2,<7",
        "SQLAlchemy>=2.0,<3",
        "psycopg[binary]>=3.2,<4",
        "alembic>=1.13,<2",
        "PyJWT[crypto]>=2.10,<3",
        "ruff==0.17.0",
    ):
        assert dep in pip_line


@pytest.mark.parametrize("worker", ["agy-runtime", "codex-runtime", "gemini-runtime"])
def test_worker_entrypoint_executes_scoped_smoke_target(worker, tmp_path):
    """Execute the worker CLI `test` entrypoint against a smoke target using only the COPY closure."""
    image_dir = tmp_path / "image"
    recipe, _ = _copy_dockerfile_closure(worker, image_dir)
    assert (
        'ENTRYPOINT ["python", "-m", "agent_workflow.workers.agent_runtime.interfaces.cli"]'
        in recipe
    )
    work_dir = tmp_path / "work"
    tests_dir = work_dir / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_pilot_smoke.py").write_text(
        "import alembic\n"
        "import jwt\n"
        "import psycopg\n"
        "import sqlalchemy\n"
        "import yaml\n\n"
        "def test_pilot_smoke():\n"
        "    assert sqlalchemy.__version__\n"
        "    assert yaml.__version__\n"
        "    assert psycopg.__version__\n"
        "    assert alembic.__version__\n"
        "    assert jwt.__version__\n",
        encoding="utf-8",
    )
    bin_dir = str(Path(sys.executable).parent)
    existing_path = os.environ.get("PATH", "")
    env = {
        "PYTHONPATH": str(image_dir),
        "PATH": f"{bin_dir}{os.pathsep}{existing_path}" if existing_path else bin_dir,
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "agent_workflow.workers.agent_runtime.interfaces.cli",
            "test",
        ],
        cwd=work_dir,
        env=env,
        input='{"targets": ["tests/test_pilot_smoke.py"]}',
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "1 passed" in result.stdout


@pytest.mark.parametrize("model", ["gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra"])
def test_codex_offline_fallback_supports_new_catalog_models(model):
    registry = RuntimeRegistry((CodexCLIPlugin(RUNTIME),))
    registry.validate_selection(
        RuntimeSpec("codex", "openai", model, "xhigh"),
        role="dev",
        phase="code",
        required_capabilities=frozenset(),
    )
