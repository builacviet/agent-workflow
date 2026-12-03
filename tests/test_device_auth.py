"""Device auth integration without reading real tokens or calling a model."""

import hashlib
import json
import runpy
import sys
import time
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_worker_config import worker_settings

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.runtime.dtos import RuntimeRequest
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.infrastructure.runtime.codex_plugin import CodexCLIPlugin
from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime
from agent_workflow.infrastructure.runtime.registry import (
    RuntimeRegistry,
    runtime_spec_from_config,
)


def test_worker_entrypoint_uses_trusted_git_module():
    source = (
        Path(__file__).resolve().parents[1]
        / "src/agent_workflow/workers/trusted_git/cli.py"
    ).read_text()
    assert "agent_workflow.workers.trusted_git.main" in source
    assert "agent_runtime" not in source


@pytest.mark.parametrize("mode", ["code", "test", "prepare", "publish", "probe"])
def test_only_code_gets_device_auth_mount(tmp_path, monkeypatch, mode):
    from agent_workflow.infrastructure.runtime import docker_runtime as module
    from agent_workflow.infrastructure.runtime import sandbox

    profile = tmp_path / "profile.json"
    profile.write_text("{}")
    pem = tmp_path / "app.pem"
    pem.write_text("synthetic")
    config = {
        "database": str(tmp_path / "disposable.sqlite3"),
        "app_id": 1,
        "installation_id": 2,
        "app_slug": "fixture-app",
        "bot_id": 123,
        "trusted_git_image_id": "sha256:" + "1" * 64,
        "agent_runtime_image_id": "sha256:" + "2" * 64,
        "model": "gpt-6-luna",
        "pem": str(pem),
        "codex_auth_volume": "techlead-review-poc_codex_auth",
        "seccomp_profile": str(profile),
        "seccomp_sha256": hashlib.sha256(profile.read_bytes()).hexdigest(),
    }
    calls, commands = [], []
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setenv("DOCKER_HOST", "unix:///fixture.sock")
    monkeypatch.setattr(module, "_require_engine", lambda: "fixture-daemon-a")
    monkeypatch.setattr(sandbox, "_require_engine", lambda: "fixture-daemon-a")
    monkeypatch.setattr(sandbox, "_local_image", lambda image, **_: image)

    def command(args):
        if args[:3] == ["docker", "volume", "inspect"]:
            commands.append(args)
            return json.dumps(
                [{"Name": args[-1], "Driver": "local", "Options": None}]
            ).encode()
        if args[:3] == ["docker", "container", "inspect"]:
            pin = (
                config["trusted_git_image_id"]
                if mode in {"prepare", "publish"}
                else config["agent_runtime_image_id"]
            )
            return pin.encode()
        commands.append(args)
        return b""

    monkeypatch.setattr(sandbox, "docker_command", command)
    monkeypatch.setattr(
        sandbox,
        "run_container",
        lambda args, *rest: calls.append(args) or b"ok",
    )
    runtime = DockerRuntime(
        worker_settings(config),
        dispatch=Mock(),
        leadership_guard=lambda: True,
        sandbox=sandbox.SandboxManager(tmp_path / "sandbox-fences"),
    )
    claim = DispatchClaim(
        "a" * 32,
        "TASK",
        "b" * 40,
        time.time() + 60,
        0,
        identity=DispatchIdentity(1, 2, "fixture-app", 123),
    )
    if mode == "code":
        registry = RuntimeRegistry((CodexCLIPlugin("sha256:" + "2" * 64),))
        request = RuntimeRequest(
            runtime_spec_from_config(worker_settings(config)),
            "dev",
            "code",
            claim.dispatch_id,
            claim.input_sha,
            frozenset({"workspace-write"}),
        )
        runtime.run_code(
            claim,
            tmp_path,
            registry.plan(request),
            request,
            "opaque prompt",
            config["agent_runtime_image_id"],
        )
    else:
        runtime.run_stage(
            claim,
            tmp_path,
            mode,
            json.dumps(
                {
                    "app_id": 1,
                    "installation_id": 2,
                    "app_slug": "fixture-app",
                    "bot_id": 123,
                }
            ),
        )
    text = " ".join(calls[0])
    assert ("src=techlead-review-poc_codex_auth" in text) == (mode == "code")
    assert bool(commands) == (mode == "code")
    assert "openai_api_key" not in text
    assert "--pull=never" in calls[0]
    assert (
        calls[0][-2]
        == config[
            "trusted_git_image_id"
            if mode in {"prepare", "publish"}
            else "agent_runtime_image_id"
        ]
    )
    assert ("coder-app.pem,readonly" in text) == (mode in {"prepare", "publish"})
    if mode in {"test", "probe"}:
        assert "--network=none" in text


@pytest.mark.parametrize("logged_in", [True, False])
def test_entry_uses_file_login_without_api_key(tmp_path, monkeypatch, logged_in):
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    auth = tmp_path / "auth"
    auth.mkdir()
    if logged_in:
        (auth / "auth.json").write_text("{}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(auth))
    monkeypatch.setenv("WFC_CODEX_MODEL", "fixture")
    monkeypatch.setattr(
        sys,
        "stdin",
        StringIO(
            json.dumps(
                {
                    "version": 1,
                    "dispatch_id": "a" * 32,
                    "input_sha": "b" * 40,
                    "spec": {
                        "runtime": "codex",
                        "provider": "openai",
                        "model": "fixture",
                        "effort": None,
                    },
                    "role": "dev",
                    "prompt": "opaque",
                    "deadline": time.time() + 60,
                }
            )
        ),
    )
    monkeypatch.setenv("CODEX_API_KEY", "synthetic-disallowed")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-disallowed")
    monkeypatch.setattr(sys, "argv", ["entry", "code"])
    calls = []

    def run(args, **kwargs):
        assert (
            "CODEX_API_KEY" not in kwargs["env"]
            and "OPENAI_API_KEY" not in kwargs["env"]
        )
        calls.append(args)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(SystemExit) as result:
        runpy.run_path(
            str(
                Path(__file__).resolve().parents[1]
                / "src/agent_workflow/workers/agent_runtime/interfaces/cli.py"
            ),
            run_name="__main__",
        )
    if logged_in:
        assert result.value.code == 0
        assert 'cli_auth_credentials_store="file"' in calls[0]
    else:
        assert result.value.code == 1
        assert not calls


@pytest.mark.parametrize("mode", ["prepare", "publish"])
@pytest.mark.parametrize("mismatch", ["config", "envelope", "boolean"])
def test_trusted_stage_rejects_identity_mismatch_before_launch(
    tmp_path, monkeypatch, mode, mismatch
):
    from agent_workflow.application.exceptions import RuntimeContractError
    from agent_workflow.infrastructure.runtime import docker_runtime as module
    from agent_workflow.infrastructure.runtime import sandbox

    config = {
        "app_id": 1,
        "installation_id": 2,
        "app_slug": "fixture-app",
        "bot_id": 123,
    }
    config.update(
        {
            "trusted_git_image_id": "sha256:" + "1" * 64,
            "agent_runtime_image_id": "sha256:" + "2" * 64,
        }
    )
    envelope = dict(config)
    if mismatch == "config":
        config["app_id"] = 4
    elif mismatch == "envelope":
        envelope["bot_id"] = 456
    else:
        envelope["app_id"] = True
    engine = sandbox.SandboxManager(tmp_path / "fences")
    monkeypatch.setattr(engine, "recovery_engine", lambda _: ("synthetic", "daemon"))
    monkeypatch.setattr(module, "_assert_selected_host", lambda _: None)
    monkeypatch.setattr(module, "_assert_daemon", lambda _: None)
    monkeypatch.setattr(sandbox, "_local_image", lambda image, **_: image)
    launch = Mock()
    monkeypatch.setattr(sandbox, "run_container", launch)
    runtime = DockerRuntime(
        worker_settings(config),
        dispatch=Mock(),
        leadership_guard=lambda: True,
        sandbox=engine,
    )
    claim = DispatchClaim(
        "a" * 32,
        "TASK",
        "b" * 40,
        time.time() + 60,
        0,
        DispatchIdentity(1, 2, "fixture-app", 123),
    )
    with pytest.raises(RuntimeContractError, match="identity"):
        runtime._docker_bound(claim, tmp_path, mode, json.dumps(envelope), None)
    launch.assert_not_called()
