"""Offline safeguards and real local Git/typed-worker integration; no Docker access."""

import importlib.util
import io
import json
import socket
import subprocess
import sys
import tarfile
import time
from dataclasses import replace
from pathlib import Path

import pytest

from agent_workflow.application.exceptions import (
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.contracts.agent_runtime import (
    AgentSpec,
    ExecuteAgentRequest,
    decode_response,
    encode_request,
)
from agent_workflow.workers.agent_runtime.application.use_cases.execute_agent import (
    ExecuteAgent,
)
from agent_workflow.workers.agent_runtime.interfaces.main import main as worker_main

HERE = Path(__file__).parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


harness = load("e2e_harness", HERE / "harness.py")
trusted = load("e2e_trusted", HERE / "trusted_fixture.py")
runtime = load("e2e_runtime", HERE / "runtime_fixture.py")
runner = load("e2e_runner", HERE.parents[2] / "scripts/run_worker_runtime_e2e.py")


def forbidden(*args, **kwargs):
    pytest.fail("unexpected external effect")


@pytest.fixture(autouse=True)
def no_external_effects(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/tmp/fixture-only/docker.sock")
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(harness.Engine, "docker", forbidden)


def test_ambient_secrets_never_reach_archived_child(monkeypatch):
    for name in (
        "NOTION_CODER_TOKEN",
        "GITHUB_TOKEN",
        "PG_RUNTIME_DSN",
        "PGSERVICE",
        "DOCKER_CONTEXT",
        "OPENAI_API_KEY",
        "GIT_CONFIG_COUNT",
        "HTTP_PROXY",
        "PYTHONPATH",
    ):
        monkeypatch.setenv(name, "do-not-propagate")
    env = runner.clean_environment()
    assert set(env) == {
        "PATH",
        "LANG",
        "HOME",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_GLOBAL",
        "GIT_TERMINAL_PROMPT",
        "PYTHONDONTWRITEBYTECODE",
    }
    assert "do-not-propagate" not in env.values()


@pytest.mark.parametrize(
    "name,kind",
    [
        ("../escaped", tarfile.REGTYPE),
        ("/escaped", tarfile.REGTYPE),
        ("linked", tarfile.SYMTYPE),
        ("hardlinked", tarfile.LNKTYPE),
        ("device", tarfile.CHRTYPE),
    ],
)
def test_archive_rejects_unsafe_members_without_writes(tmp_path, name, kind):
    archive = tmp_path / "source.tar"
    with tarfile.open(archive, "w") as stream:
        item = tarfile.TarInfo(name)
        item.type = kind
        item.linkname = (
            "/etc/passwd" if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE) else ""
        )
        stream.addfile(item)
    destination = tmp_path / "source"
    destination.mkdir()
    with pytest.raises(ValueError, match="unsafe committed"):
        runner.extract_source(archive, destination)
    assert not list(destination.iterdir())


@pytest.mark.parametrize(
    "flag,value",
    [
        ("--docker-host", "unix:///var/run/docker.sock"),
        ("--docker-host", "tcp://remote:2375"),
        ("--postgres-image", "postgres:16"),
        ("--expected-head", "invalid"),
    ],
)
def test_runner_refuses_unsafe_options_before_git_or_docker(monkeypatch, flag, value):
    options = {
        "--docker-host": "unix:///var/tmp/disposable/docker.sock",
        "--daemon-id": "disposable-daemon",
        "--postgres-image": "postgres@sha256:" + "a" * 64,
        "--expected-head": "b" * 40,
    }
    options[flag] = value
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "runner",
            "--authorize-disposable-engine",
            *[part for pair in options.items() for part in pair],
        ],
    )
    monkeypatch.setattr(runner, "git", forbidden)
    with pytest.raises(SystemExit) as error:
        runner.main()
    assert error.value.code == 2


def test_runner_requires_reviewed_clean_head(monkeypatch):
    options = [
        "runner",
        "--authorize-disposable-engine",
        "--docker-host",
        "unix:///var/tmp/isolated/docker.sock",
        "--daemon-id",
        "disposable-daemon",
        "--postgres-image",
        "postgres@sha256:" + "a" * 64,
        "--expected-head",
        "b" * 40,
    ]
    monkeypatch.setattr(sys, "argv", options)
    monkeypatch.setattr(
        runner, "git", lambda *args: b"" if args[0] == "status" else b"c" * 40
    )
    with pytest.raises(SystemExit):
        runner.main()
    monkeypatch.setattr(runner, "git", lambda *args: b" M tracked.py")
    with pytest.raises(SystemExit):
        runner.main()


@pytest.mark.parametrize("volumes", [harness.AUTH_VOLUME + "\n", "foreign-volume\n"])
def test_preflight_never_inspects_or_reuses_existing_volume(
    tmp_path, monkeypatch, volumes
):
    from agent_workflow.infrastructure.runtime import sandbox

    engine = harness.Engine(tmp_path, "isolated-daemon")
    monkeypatch.setattr(sandbox, "_require_engine", lambda: "isolated-daemon")
    calls = []

    def docker(*args, **kwargs):
        calls.append(args)
        return volumes.encode() if args[:2] == ("volume", "ls") else b""

    monkeypatch.setattr(engine, "docker", docker)
    with pytest.raises(AssertionError):
        engine.preflight()
    assert calls == [("container", "ls", "-aq"), ("volume", "ls", "-q")]
    assert engine.resources == []


def test_volume_race_refuses_before_create(tmp_path, monkeypatch):
    engine = harness.Engine(tmp_path, "isolated-daemon")
    calls = []

    def docker(*args, **kwargs):
        calls.append(args)
        return harness.AUTH_VOLUME.encode()

    monkeypatch.setattr(engine, "docker", docker)
    with pytest.raises(AssertionError, match="appeared"):
        engine.volume()
    assert calls == [("volume", "ls", "-q")]
    assert engine.resources == []


def test_cleanup_refuses_foreign_ambiguous_volume_and_retains_evidence(
    tmp_path, monkeypatch
):
    engine = harness.Engine(tmp_path, "isolated-daemon")
    engine.intent("volume", harness.AUTH_VOLUME)
    calls = []

    def docker(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("volume", "ls"):
            return harness.AUTH_VOLUME.encode()
        if args[:2] == ("volume", "inspect"):
            return json.dumps(
                [{"Name": harness.AUTH_VOLUME, "Labels": {harness.LABEL: "foreign"}}]
            ).encode()
        return b""

    monkeypatch.setattr(engine, "docker", docker)
    assert not engine.cleanup()
    assert not any("rm" in call for call in calls)
    assert engine.report["cleanup"] == "FAIL"
    assert (
        harness.AUTH_VOLUME
        in json.loads((tmp_path / "journal.json").read_text())["resources"][0]["name"]
    )


def test_cleanup_only_removes_independently_owned_resource(tmp_path, monkeypatch):
    engine = harness.Engine(tmp_path, "isolated-daemon")
    item = engine.intent("container", "exact-run-owned")
    item["id"] = "a" * 64
    removed = []

    def docker(*args, **kwargs):
        if args[:2] == ("container", "ls"):
            return b"foreign\n" if removed else b"exact-run-owned\nforeign\n"
        if args[:2] == ("container", "inspect"):
            return json.dumps(
                [{"Id": "a" * 64, "Config": {"Labels": {harness.LABEL: engine.run_id}}}]
            ).encode()
        removed.append(args)
        return b""

    monkeypatch.setattr(engine, "docker", docker)
    assert engine.cleanup()
    assert removed == [("container", "rm", "-f", "exact-run-owned")]
    assert item["cleaned"]


def test_daemon_change_blocks_mutating_command(tmp_path, monkeypatch):
    engine = harness.Engine(tmp_path, "isolated-daemon")
    # Restore real method while mocking only the OS boundary; never invoke Docker.
    fresh = load("fresh_harness", HERE / "harness.py")
    method = fresh.Engine.docker
    calls = []

    def command(args, **kwargs):
        calls.append(args)
        return b"different-daemon"

    monkeypatch.setattr(fresh, "command", command)
    with pytest.raises(AssertionError, match="identity changed"):
        method(engine, "volume", "create", "unsafe")
    assert calls == [
        [
            "docker",
            "--host",
            "unix:///var/tmp/fixture-only/docker.sock",
            "info",
            "--format",
            "{{.ID}}",
        ]
    ]


def request(case="success"):
    return ExecuteAgentRequest(
        1,
        "a" * 32,
        "b" * 40,
        AgentSpec("codex", "openai", "gpt-6.1-sol", None),
        "dev",
        "fixture task\n" + json.dumps({"description": case}),
        time.time() + 10,
    )


@pytest.mark.parametrize(
    "case,error",
    [
        ("failed-code", RuntimeExecutionError),
        ("stale-result", RuntimeContractError),
        ("mismatched-result", RuntimeContractError),
    ],
)
def test_real_execute_agent_rejects_fixture_faults(tmp_path, monkeypatch, case, error):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(error):
        ExecuteAgent(runtime.FixtureExecutor()).execute(request(case))
    assert not (tmp_path / "result.json").exists()


def test_expired_request_never_calls_executor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeExecutionError):
        ExecuteAgent(runtime.FixtureExecutor()).execute(replace(request(), deadline=1))
    assert not list(tmp_path.iterdir())


def test_wire_entrypoint_exact_binding_and_failed_test_fixture(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for case in ("success", "failed-test"):
        source = request(case)
        output = io.StringIO()
        assert (
            worker_main(
                use_case=ExecuteAgent(runtime.FixtureExecutor()),
                stdin=io.StringIO(encode_request(source)),
                stdout=output,
            )
            == 0
        )
        receipt = decode_response(output.getvalue().strip())
        assert (receipt.dispatch_id, receipt.input_sha, receipt.spec) == (
            source.dispatch_id,
            source.input_sha,
            source.spec,
        )
        assert (tmp_path / "answer.py").read_text() == (
            "ANSWER = 42\n" if case == "success" else "ANSWER = 0\n"
        )


def test_real_trusted_use_cases_local_git_publish_and_deterministic_handoff(
    tmp_path, monkeypatch
):
    seed = tmp_path / "seed"
    base = harness.seed_repository(seed)
    bundle = tmp_path / "seed.bundle"
    harness.command(["git", "-C", str(seed), "bundle", "create", str(bundle), "HEAD"])
    monkeypatch.setattr(trusted, "SEED_BUNDLE", bundle)
    for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(name, "2000-01-01T00:00:00Z")
    heads = []
    for attempt in range(2):
        root = tmp_path / str(attempt)
        root.mkdir()
        monkeypatch.setattr(trusted, "ROOT", root)
        data = {
            "deadline": time.time() + 30,
            "input_sha": base,
            "context": {
                "repository": "builacviet/agent-workflow",
                "branch": "codex/fixture",
                "base_sha": base,
                "task_id": "E2E",
                "context_paths": ["handoff.md"],
                "current_head_sha": None,
                "status": "AWAITING_HANDOFF",
                "completed_review_rounds": 0,
            },
            "write_paths": ["answer.py", "handoff.md"],
            "handoff_path": "handoff.md",
            "test_summary": "fixture pytest exit 0",
        }
        trusted.execute("prepare", data)
        assert not (root / "source/.git").exists()
        monkeypatch.chdir(root / "source")
        ExecuteAgent(runtime.FixtureExecutor()).execute(request())
        tests = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "test_answer.py"],
            cwd=root / "source",
            capture_output=True,
            timeout=20,
        )
        assert tests.returncode == 0, tests.stdout
        trusted.execute("publish", data)
        result = json.loads((root / "result.json").read_text())
        head = (
            harness.command(
                [
                    "git",
                    "-C",
                    str(root / "remote.git"),
                    "rev-parse",
                    "refs/heads/codex/fixture",
                ]
            )
            .decode()
            .strip()
        )
        assert result["head_sha"] == head and result["input_sha"] == base
        handoff = harness.command(
            ["git", "-C", str(root / "remote.git"), "show", head + ":handoff.md"]
        ).decode()
        assert "Task: E2E" in handoff and base in handoff and "exit 0" in handoff
        assert (
            harness.command(
                ["git", "-C", str(root / "remote.git"), "show", head + ":answer.py"]
            )
            == b"ANSWER = 42\n"
        )
        heads.append(head)
    assert heads[0] == heads[1]


def test_fixture_seccomp_denies_sockets_and_preserves_local_git(tmp_path):
    code = """
import errno, socket, subprocess, sys
sys.path.insert(0, sys.argv[1])
from deny_network import deny_network
deny_network()
for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
    try:
        socket.socket(family)
    except OSError as error:
        assert error.errno == errno.EPERM
    else:
        raise AssertionError('fixture could create a socket')
subprocess.run(['git', 'init', '--bare', sys.argv[2]], check=True, capture_output=True, timeout=10)
# Descendants must inherit the restriction too, not only this interpreter.
subprocess.run([sys.executable, '-c', 'import socket; socket.socket()'], capture_output=True, timeout=10, check=False).returncode == 1 or sys.exit(1)
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(HERE), str(tmp_path / "repo.git")],
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "repo.git/HEAD").is_file()


def test_fixture_seccomp_unknown_abi_fails_closed(monkeypatch):
    network = load("fixture_network", HERE / "deny_network.py")
    monkeypatch.setattr(network.platform, "machine", lambda: "unknown")
    monkeypatch.setattr(network.ctypes, "CDLL", forbidden)
    with pytest.raises(RuntimeError, match="requires Linux"):
        network.deny_network()


def test_archive_extracts_only_ordinary_committed_content(tmp_path):
    archive = tmp_path / "source.tar"
    with tarfile.open(archive, "w") as stream:
        item = tarfile.TarInfo("nested/tool.py")
        item.size = 4
        item.mode = 0o4755
        stream.addfile(item, io.BytesIO(b"pass"))
    destination = tmp_path / "source"
    destination.mkdir()
    runner.extract_source(archive, destination)
    target = destination / "nested/tool.py"
    assert target.read_bytes() == b"pass"
    assert target.stat().st_mode & 0o7777 == 0o755


def test_failure_after_binding_before_any_stage_retains_recovery_evidence(
    tmp_path, monkeypatch
):
    from agent_workflow.infrastructure.runtime import docker_runtime

    class Dispatch:
        def is_pre_launch(self, dispatch_id):
            return False

        def retire_pre_launch(self, dispatch_id):
            pass

    engine = harness.Engine(tmp_path, "isolated-daemon")
    monkeypatch.setattr(
        docker_runtime,
        "_selected_host",
        lambda: "unix:///var/tmp/fixture-only/docker.sock",
    )
    monkeypatch.setattr(docker_runtime, "_require_engine", lambda: "isolated-daemon")
    runtime = harness.make_runtime(
        engine, {}, Dispatch(), lambda: True, tmp_path / "fixture-fences"
    )
    dispatch_id = "c" * 32
    with pytest.raises(RuntimeError, match="before first launch"):
        with runtime.bind_engine(dispatch_id):
            raise RuntimeError("before first launch")
    journal = json.loads((tmp_path / "journal.json").read_text())
    assert journal["dispatches"] == [dispatch_id]
    assert runtime.sandbox._engine_path(dispatch_id).exists()
    monkeypatch.setattr(engine, "docker", lambda *args, **kwargs: b"")
    assert not engine.cleanup()
    assert engine.report["terminal_state"] == "NOT VERIFIED"
    assert engine.report["retained_engine_pins"] == [
        f"fixture-fences/{dispatch_id}.engine"
    ]
    assert runtime.sandbox._engine_path(dispatch_id).exists()
