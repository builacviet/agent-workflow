"""AC2/3: isolated execution, direct DI and real CLI failure behavior."""

import json
import os
import subprocess
import sys
from dataclasses import asdict, replace
from io import StringIO

import pytest

from agent_workflow.application.exceptions import (
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.contracts.agent_runtime import (
    AgentSpec,
    ExecuteAgentRequest,
    ExecuteAgentResponse,
)
from agent_workflow.workers.agent_runtime.composition.dependencies import (
    create_execute_agent,
)
from agent_workflow.workers.agent_runtime.interfaces.main import main

CANARY = "SYNTHETIC_SECRET_CANARY"


def request():
    return ExecuteAgentRequest(
        1,
        "a" * 32,
        "b" * 40,
        AgentSpec("codex", "openai", "model", None),
        "dev",
        CANARY,
        100.0,
    )


class FakeExecutor:
    def __init__(self, transform=lambda value: value):
        self.calls = []
        self.transform = transform

    def execute(self, req):
        self.calls.append(req)
        return self.transform(
            ExecuteAgentResponse(
                req.version,
                req.dispatch_id,
                req.input_sha,
                req.spec,
                "1.0",
                0,
            )
        )


def test_di_factory_constructs_without_execution():
    executor = FakeExecutor()
    app = create_execute_agent(executor, clock=lambda: 10)
    assert executor.calls == []
    result = app.execute(request())
    assert executor.calls == [request()]
    assert result.declared_runtime_version == "1.0"
    assert result.exit_code == 0


@pytest.mark.parametrize(
    "field,bad",
    [
        ("version", 2),
        ("version", True),
        ("dispatch_id", "c" * 32),
        ("input_sha", "c" * 40),
        ("spec", AgentSpec("other", "openai", "model", None)),
        ("declared_runtime_version", ""),
        ("exit_code", True),
        ("exit_code", 0.0),
        ("exit_code", 1),
        ("exit_code", -1),
    ],
)
def test_response_provenance_and_exit_fail_closed(field, bad):
    def corrupt(value):
        object.__setattr__(value, field, bad)
        return value

    executor = FakeExecutor(corrupt)
    with pytest.raises((RuntimeContractError, RuntimeExecutionError)):
        create_execute_agent(executor, clock=lambda: 10).execute(request())
    assert len(executor.calls) == 1


@pytest.mark.parametrize("bad", [None, {}, 0, "CANARY"])
def test_wrong_response_shape(bad):
    executor = FakeExecutor(lambda _: bad)
    with pytest.raises(RuntimeContractError):
        create_execute_agent(executor, clock=lambda: 10).execute(request())
    assert len(executor.calls) == 1


@pytest.mark.parametrize(
    "field,bad",
    [
        ("version", True),
        ("prompt", ""),
        ("deadline", float("nan")),
        ("spec", {}),
        ("role", "qc"),
    ],
)
def test_direct_invalid_typed_request_never_invokes_executor(field, bad):
    req = request()
    object.__setattr__(req, field, bad)
    executor = FakeExecutor()
    with pytest.raises(RuntimeContractError):
        create_execute_agent(executor, clock=lambda: 10).execute(req)
    assert executor.calls == []


def test_direct_nested_spec_revalidated():
    req = request()
    object.__setattr__(req.spec, "model", "")
    executor = FakeExecutor()
    with pytest.raises(RuntimeContractError):
        create_execute_agent(executor, clock=lambda: 10).execute(req)
    assert executor.calls == []


def test_untyped_request_rejected_without_effect():
    executor = FakeExecutor()
    with pytest.raises(RuntimeContractError):
        create_execute_agent(executor).execute(asdict(request()))
    assert executor.calls == []


@pytest.mark.parametrize("now", [100, 101, float("nan"), float("inf"), True])
def test_expired_or_invalid_clock_before_execution(now):
    executor = FakeExecutor()
    with pytest.raises(RuntimeExecutionError):
        create_execute_agent(executor, clock=lambda: now).execute(request())
    assert executor.calls == []


def test_deadline_checked_after_execution():
    times = iter([99, 100])
    executor = FakeExecutor()
    with pytest.raises(RuntimeExecutionError):
        create_execute_agent(executor, clock=lambda: next(times)).execute(request())
    assert len(executor.calls) == 1


def test_executor_exception_sanitized_without_retry():
    def fail(_):
        raise ValueError(CANARY)

    executor = FakeExecutor(fail)
    with pytest.raises(RuntimeExecutionError) as error:
        create_execute_agent(executor, clock=lambda: 10).execute(request())
    assert CANARY not in str(error.value)
    assert len(executor.calls) == 1


def test_missing_executor_fails_closed():
    with pytest.raises(RuntimeExecutionError):
        create_execute_agent(clock=lambda: 10).execute(request())


def test_cli_roundtrip_direct_use_case_and_output_isolation():
    def noisy(response):
        print(CANARY)
        print(CANARY, file=sys.stderr)
        return response

    executor = FakeExecutor(noisy)
    output, errors = StringIO(), StringIO()
    status = main(
        use_case=create_execute_agent(executor, clock=lambda: 10),
        stdin=StringIO(json.dumps(asdict(request()))),
        stdout=output,
        stderr=errors,
    )
    assert status == 0
    assert len(executor.calls) == 1
    assert len(output.getvalue().splitlines()) == 1
    data = json.loads(output.getvalue())
    assert data == asdict(
        ExecuteAgentResponse(
            1,
            request().dispatch_id,
            request().input_sha,
            request().spec,
            "1.0",
            0,
        )
    )
    assert CANARY not in output.getvalue() + errors.getvalue()
    assert errors.getvalue() == ""


@pytest.mark.parametrize(
    "payload",
    [
        "{",
        '{"prompt":"' + CANARY + '","prompt":"duplicate"}',
        json.dumps(asdict(replace(request(), deadline=2_000_000_000))),
    ],
)
def test_real_module_cli_fails_closed(payload):
    result = subprocess.run(
        [sys.executable, "-m", "agent_workflow.workers.agent_runtime.interfaces.main"],
        input=payload,
        text=True,
        capture_output=True,
        timeout=10,
        env={**os.environ, "PYTHONPATH": "src"},
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "agent runtime failed\n"
    assert CANARY not in result.stderr


def test_cli_exception_redacted_and_no_success_output():
    def fail(_):
        print(CANARY)
        raise RuntimeError(CANARY)

    output, errors = StringIO(), StringIO()
    executor = FakeExecutor(fail)
    assert (
        main(
            use_case=create_execute_agent(executor, clock=lambda: 10),
            stdin=StringIO(json.dumps(asdict(request()))),
            stdout=output,
            stderr=errors,
        )
        == 1
    )
    assert output.getvalue() == ""
    assert errors.getvalue() == "agent runtime failed\n"
    assert len(executor.calls) == 1


def test_test_stage_uses_scoped_runner_without_agent(monkeypatch, capsys):
    from agent_workflow.application.runtime.isolated_test import VerificationResult
    from agent_workflow.interfaces.cli import dispatch_verify
    from agent_workflow.workers.agent_runtime.interfaces import cli

    requests = []

    class Runner:
        def run(self, request):
            requests.append(request)
            return VerificationResult(
                True, None, 0, "1 passed", None, ("tests/test_alpha.py",), (), ()
            )

    monkeypatch.setattr(dispatch_verify, "create_verify_fast_runner", lambda: Runner())
    monkeypatch.setattr(
        sys,
        "stdin",
        StringIO(
            json.dumps(
                {
                    "changed_files": ["src/alpha.py"],
                    "allowed_write_paths": ["src"],
                    "requested_tests": ["tests/test_alpha.py"],
                }
            )
        ),
    )
    monkeypatch.setattr(sys, "argv", ["worker", "test"])
    monkeypatch.setattr(cli, "_CODE_AGENT_FACTORIES", {})
    called = []

    def invoke(args):
        called.append(args)
        return dispatch_verify.main()

    monkeypatch.setattr(cli, "run", invoke)
    assert cli.main() == 0
    assert called == [
        [sys.executable, "-P", "-m", "agent_workflow.interfaces.cli.dispatch_verify"]
    ]
    assert json.loads(capsys.readouterr().out)["tests_run"] == ["tests/test_alpha.py"]
    assert requests[0].profile.require_scoped_tests
    assert not requests[0].profile.auto_fix_lint


def test_runtime_images_bundle_scoped_verification_without_runtime_installs():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for name in (
        "agy-runtime.Dockerfile",
        "agent-runtime.Dockerfile",
        "gemini-runtime.Dockerfile",
    ):
        text = (root / "docker" / name).read_text()
        assert "application/runtime/isolated_test.py" in text
        assert "infrastructure/runtime/verify_fast.py" in text
        assert "COPY src/agent_workflow /opt/worker-src/agent_workflow" not in text
        assert "'ruff==0.17.0'" in text
        assert "'SQLAlchemy>=2,<3'" in text
        assert "'PyYAML>=6.0.2,<7'" in text
        assert 'ENTRYPOINT ["python", "-P", "-m"' in text
