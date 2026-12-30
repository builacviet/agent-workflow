"""Controller to worker CLI roundtrip and strict pre-launch/receipt rejection."""

import json
import runpy
import sys
from dataclasses import asdict, replace
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.application.runtime.dtos import RuntimeRequest, RuntimeSpec
from agent_workflow.contracts import agent_runtime as wire
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.infrastructure.runtime.codex_plugin import CodexCLIPlugin
from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime
from agent_workflow.infrastructure.runtime.registry import RuntimeRegistry
from agent_workflow.infrastructure.runtime.sandbox import SandboxManager
from agent_workflow.workers.agent_runtime.infrastructure import codex_executor
from tests.unit.infrastructure.test_worker_config import worker_settings


@pytest.fixture
def boundary(tmp_path, monkeypatch):
    from agent_workflow.infrastructure.runtime import docker_runtime

    monkeypatch.setattr(docker_runtime.time, "time", lambda: 100)
    runtime = DockerRuntime(
        worker_settings(
            {
                "model": "gpt-6-luna",
                "trusted_git_image_id": "sha256:" + "1" * 64,
                "agent_runtime_image_id": "sha256:" + "2" * 64,
            }
        ),
        dispatch=Mock(),
        leadership_guard=lambda: True,
        sandbox=SandboxManager(tmp_path / "fences"),
    )
    claim = DispatchClaim(
        "a" * 32, "TASK", "b" * 40, 150, 0, DispatchIdentity(1, 2, "fixture-app", 123)
    )
    request = RuntimeRequest(
        RuntimeSpec("codex", "openai", "gpt-6-luna"),
        "dev",
        "code",
        claim.dispatch_id,
        claim.input_sha,
    )
    launch = Mock(return_value=b"typed receipt")
    monkeypatch.setattr(runtime, "run_stage", launch)
    return runtime, claim, request, launch


def receipt(request):
    return wire.ExecuteAgentResponse(
        1,
        request.dispatch_id,
        request.input_sha,
        wire.AgentSpec(
            runtime=request.spec.runtime,
            provider=request.spec.provider,
            model=request.spec.model,
            effort=request.spec.effort,
        ),
        "0.161.0",
        0,
    )


def test_controller_to_entrypoint_to_executor_to_registry(
    boundary, tmp_path, monkeypatch
):
    runtime, claim, request, launch = boundary
    registry = RuntimeRegistry((CodexCLIPlugin("sha256:" + "2" * 64),))
    auth = tmp_path / "auth"
    auth.mkdir()
    (auth / "auth.json").write_text("{}")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(auth))
    monkeypatch.setenv("WFC_PLUGIN_MODEL", request.spec.model)
    monkeypatch.setenv("WFC_RUNTIME_SECONDS", "40")
    process = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(codex_executor.subprocess, "run", process)
    output, errors = StringIO(), StringIO()

    def run_stage(claim_arg, source, mode, payload, *, code_plan):
        assert claim_arg is claim and mode == "code"
        decoded = wire.decode_request(payload)
        assert decoded.deadline <= claim.deadline
        assert decoded.spec == receipt(request).spec
        assert code_plan == registry.plan(request)
        monkeypatch.setattr(sys, "stdin", StringIO(payload))
        monkeypatch.setattr(sys, "stdout", output)
        monkeypatch.setattr(sys, "stderr", errors)
        monkeypatch.setattr(sys, "argv", ["runtime_cli", "code"])
        with pytest.raises(SystemExit) as result:
            runpy.run_path(
                str(
                    Path(__file__).resolve().parents[3]
                    / "src/agent_workflow/workers/agent_runtime/interfaces/cli.py"
                ),
                run_name="__main__",
            )
        assert result.value.code == 0
        return output.getvalue().encode()

    monkeypatch.setattr(runtime, "run_stage", run_stage)
    payload, image = runtime.run_code(
        claim,
        tmp_path,
        registry.plan(request),
        request,
        "opaque λ\nprompt",
        "sha256:" + "2" * 64,
    )
    result = registry.result(request, payload, observed_image_id=image)
    assert result.telemetry == "UNVERIFIED"
    assert result.observed_model is result.observed_effort is None
    assert result.observed_image_id == "sha256:" + "2" * 64
    assert errors.getvalue() == ""
    assert process.call_args.kwargs["input"] == "opaque λ\nprompt"
    assert process.call_args.kwargs["timeout"] == 40
    assert "opaque" not in output.getvalue()


@pytest.mark.parametrize(
    "mutation",
    [
        "dispatch",
        "input",
        "role",
        "phase",
        "model",
        "provider",
        "effort",
        "oversize",
        "blank",
        "shape",
    ],
)
def test_reject_before_launch(boundary, tmp_path, mutation):
    runtime, claim, request, launch = boundary
    plan = CodexCLIPlugin("sha256:" + "2" * 64).plan(request)
    prompt = "opaque"
    if mutation in {"dispatch", "input", "role", "phase"}:
        field, value = {
            "dispatch": ("dispatch_id", "c" * 32),
            "input": ("input_sha", "c" * 40),
            "role": ("role", "qc"),
            "phase": ("phase", "test"),
        }[mutation]
        request = replace(request, **{field: value})
    elif mutation in {"model", "provider", "effort"}:
        request = replace(request, spec=replace(request.spec, **{mutation: "other"}))
    elif mutation == "oversize":
        prompt = "λ" * wire.MAX_REQUEST_CHARS
    elif mutation == "blank":
        prompt = " \n"
    else:
        request = asdict(request)
    with pytest.raises(RuntimeContractError):
        runtime.run_code(claim, tmp_path, plan, request, prompt, "sha256:" + "2" * 64)
    launch.assert_not_called()


def test_unicode_character_limit_and_operation_deadline(
    boundary, tmp_path, monkeypatch
):
    runtime, claim, request, launch = boundary
    from agent_workflow.infrastructure.runtime import docker_runtime

    monkeypatch.setattr(docker_runtime, "operation_timeout", lambda _: 5)
    runtime.run_code(
        claim,
        tmp_path,
        CodexCLIPlugin("sha256:" + "2" * 64).plan(request),
        request,
        "λ" * 200000,
        "sha256:" + "2" * 64,
    )
    decoded = wire.decode_request(launch.call_args.args[3])
    assert decoded.prompt == "λ" * 200000
    assert decoded.deadline == 105
    base = wire.encode_request(replace(decoded, prompt="x"))
    exact = replace(decoded, prompt="λ" * (wire.MAX_REQUEST_CHARS - len(base) + 1))
    assert len(wire.encode_request(exact)) == wire.MAX_REQUEST_CHARS
    with pytest.raises(ValueError):
        wire.encode_request(replace(exact, prompt=exact.prompt + "λ"))


@pytest.mark.parametrize(
    "mutation",
    [
        "dispatch_id",
        "input_sha",
        "spec",
        "declared_runtime_version",
        "exit_code",
        "bool",
        "float",
        "version",
        "missing",
        "extra",
        "duplicate",
        "nested_duplicate",
        "malformed",
        "noisy",
        "oversize",
        "raw",
        "utf8",
    ],
)
def test_strict_receipt(boundary, mutation):
    _, _, request, _ = boundary
    data = asdict(receipt(request))
    if mutation in {
        "dispatch_id",
        "input_sha",
        "declared_runtime_version",
        "exit_code",
        "version",
    }:
        data[mutation] = {
            "dispatch_id": "c" * 32,
            "input_sha": "c" * 40,
            "declared_runtime_version": "wrong",
            "exit_code": 1,
            "version": 3,
        }[mutation]
    elif mutation == "spec":
        data["spec"]["model"] = "wrong"
    elif mutation in {"bool", "float"}:
        data["exit_code"] = False if mutation == "bool" else 0.0
    elif mutation == "missing":
        del data["input_sha"]
    elif mutation == "extra":
        data["observed_model"] = "fabricated"
    payload = json.dumps(data)
    if mutation == "duplicate":
        payload = payload.replace('"version":', '"version": 1, "version":')
    elif mutation == "nested_duplicate":
        payload = payload.replace('"model":', '"model": "other", "model":')
    elif mutation in {"malformed", "noisy", "oversize", "raw"}:
        payload = {
            "malformed": "{",
            "noisy": "log\n" + payload,
            "oversize": " " * (wire.MAX_RESPONSE_CHARS + 1),
            "raw": "old CLI output",
        }[mutation]
    output = b"\xff" if mutation == "utf8" else payload.encode()
    if mutation == "noisy":
        result = RuntimeRegistry((CodexCLIPlugin("sha256:" + "2" * 64),)).result(
            request, output, observed_image_id="sha256:" + "2" * 64
        )
        assert result.exit_code == 0
    else:
        with pytest.raises(RuntimeContractError, match="invalid Codex receipt"):
            RuntimeRegistry((CodexCLIPlugin("sha256:" + "2" * 64),)).result(
                request, output, observed_image_id="sha256:" + "2" * 64
            )


def test_shared_fake_host_with_real_codex_registry_runs_all_phases():
    # PG lifecycle tests reuse this host. Exercise its real registry seam offline
    # too, so a skipped PG suite cannot hide a raw-output fixture regression.
    from tests.unit.application.test_agent_runtime import (
        HEAD,
        FakeDispatch,
        FakeRuntime,
        make_service,
        run,
    )

    calls = []
    host = FakeRuntime(calls)
    service = make_service(host, FakeDispatch(calls), require_ci_tracking=False)
    service._registry = RuntimeRegistry((CodexCLIPlugin("sha256:" + "2" * 64),))
    service._runtime_spec = lambda: RuntimeSpec("codex", "openai", "gpt-6-luna")
    assert run(service) == HEAD
    assert "test" in calls and "publish" in calls and "handoff" in calls
    evidence = next(
        call for call in calls if isinstance(call, tuple) and call[0] == "evidence"
    )
    assert evidence[4:8] == ("codex", "0.161.0", "sha256:" + "2" * 64, "UNVERIFIED")
