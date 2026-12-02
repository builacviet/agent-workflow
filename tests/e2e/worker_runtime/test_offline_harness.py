"""Offline safeguards and real local Git/typed-worker integration; no Docker access."""

import importlib.util
import io
import json
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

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


def test_harness_environment_has_private_writable_docker_state(tmp_path, monkeypatch):

    for name in (
        "HOME",
        "DOCKER_CONFIG",
        "BUILDX_CONFIG",
        "DOCKER_AUTH_CONFIG",
        "XDG_CONFIG_HOME",
        "GITHUB_TOKEN",
    ):
        monkeypatch.setenv(name, "/foreign/credentials")
    env = runner.harness_environment(tmp_path)
    assert env["HOME"] == str(tmp_path / "home")
    assert env["DOCKER_CONFIG"] == str(tmp_path / "home/.docker")
    assert set(env) == set(runner.clean_environment()) | {"DOCKER_CONFIG"}
    assert "/foreign/credentials" not in env.values()
    for name in ("HOME", "DOCKER_CONFIG"):
        path = Path(env[name])
        assert path.stat().st_mode & 0o777 == 0o700
        assert list(path.iterdir()) == (
            [Path(env["DOCKER_CONFIG"])] if name == "HOME" else []
        )
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import os,pathlib; pathlib.Path(os.environ['DOCKER_CONFIG'], 'buildx').mkdir()",
        ],
        env=env,
        check=True,
    )
    assert (tmp_path / "home/.docker/buildx").is_dir()


@pytest.mark.parametrize(
    "error, expected",
    [
        (
            subprocess.CalledProcessError(
                1,
                ["secret-argv"],
                stderr=b"mkdir /nonexistent: permission denied secret-stderr",
            ),
            {"reason": "permission_denied", "exit_code": 1},
        ),
        (
            subprocess.CalledProcessError(42, ["secret-argv"], stderr=b"secret-stderr"),
            {"reason": "nonzero_exit", "exit_code": 42},
        ),
        (
            subprocess.TimeoutExpired(["secret-argv"], 30, output=b"secret-stdout"),
            {"reason": "timeout", "timeout_seconds": 30},
        ),
        (
            OSError(2, "secret-stderr", "secret-path"),
            {"reason": "os_error", "errno": 2},
        ),
    ],
)
def test_command_failure_diagnostics_never_include_raw_output(
    monkeypatch, error, expected
):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(harness.FixtureCommandError) as caught:
        harness.command(["secret-argv"])
    assert caught.value.diagnostic == expected
    assert "secret" not in str(caught.value) + json.dumps(caught.value.diagnostic)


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
        ("--docker-host", "unix:///tmp/../docker.sock"),
        ("--docker-host", "tcp://remote:2375"),
        ("--postgres-image", "postgres:16"),
        ("--expected-head", "invalid"),
    ],
)
def test_runner_refuses_unsafe_options_before_git_or_docker(monkeypatch, flag, value):
    options = {
        "--docker-host": "unix:///var/tmp/disposable/docker.sock",
        "--postgres-image": "postgres@sha256:" + "a" * 64,
        "--expected-head": "b" * 40,
    }
    options[flag] = value
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "runner",
            "--authorize-local-e2e",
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
        "--authorize-local-e2e",
        "--docker-host",
        "unix:///var/tmp/isolated/docker.sock",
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


def test_shared_preflight_permits_foreign_resources_without_inspection(
    tmp_path, monkeypatch
):
    from agent_workflow.infrastructure.runtime import sandbox

    engine = harness.Engine(tmp_path, "shared-daemon")
    monkeypatch.setattr(sandbox, "_require_engine", lambda: "shared-daemon")
    # Any inventory/inspect/mutation is unnecessary for shared-engine admission.
    engine.preflight()
    assert engine.report["checks"]["preflight"] == "PASS"
    assert engine.resources == []


def test_volume_race_refuses_before_create(tmp_path, monkeypatch):
    engine = harness.Engine(tmp_path, "isolated-daemon")
    calls = []

    def docker(*args, **kwargs):
        calls.append(args)
        return engine.auth_volume.encode()

    monkeypatch.setattr(engine, "docker", docker)
    with pytest.raises(AssertionError, match="appeared"):
        engine.volume()
    assert calls == [("volume", "ls", "-q")]
    assert engine.resources == []


def test_cleanup_refuses_foreign_ambiguous_volume_and_retains_evidence(
    tmp_path, monkeypatch
):
    engine = harness.Engine(tmp_path, "isolated-daemon")
    item = engine.intent("volume", engine.auth_volume)
    item["id"] = engine.auth_volume
    calls = []

    def docker(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("volume", "ls"):
            return engine.auth_volume.encode()
        if args[:2] == ("volume", "inspect"):
            return json.dumps(
                [{"Name": engine.auth_volume, "Labels": {harness.LABEL: "foreign"}}]
            ).encode()
        return b""

    monkeypatch.setattr(engine, "docker", docker)
    assert not engine.cleanup()
    assert not any("rm" in call for call in calls)
    assert engine.report["cleanup"] == "NOT VERIFIED"
    assert (
        engine.auth_volume
        in json.loads((tmp_path / "report.json").read_text())["resources"][0]["name"]
    )


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "network_collision",
        "internal",
        "empty",
        "null",
        "wildcard",
        "extra",
        "port",
        "network",
    ],
)
def test_postgres_requires_owned_bridge_and_exact_loopback_binding(
    tmp_path, monkeypatch, fault
):
    from unittest.mock import MagicMock

    import psycopg

    engine = harness.Engine(tmp_path, "fixture-daemon")
    network = f"wfc-e2e-{engine.run_id}-pg"
    image = "sha256:" + "a" * 64
    calls = []
    options_seen = []
    bindings = [{"HostIp": "127.0.0.1", "HostPort": "49152"}]
    if fault == "empty":
        bindings = []
    elif fault == "null":
        bindings = None
    elif fault == "wildcard":
        bindings[0]["HostIp"] = "0.0.0.0"
    elif fault == "extra":
        bindings.append({"HostIp": "::", "HostPort": "49152"})
    elif fault == "port":
        bindings[0]["HostPort"] = "0"

    def docker(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("network", "ls"):
            return (network if fault == "network_collision" else "foreign").encode()
        return b""

    def inspect(kind, name):
        if kind == "image":
            return {"Id": image}
        if kind == "network":
            return {
                "Id": "b" * 64,
                "Driver": "bridge",
                "Internal": fault == "internal",
                "Labels": {harness.LABEL: engine.run_id},
            }
        return {
            "NetworkSettings": {
                "Ports": {"5432/tcp": bindings},
                "Networks": {("foreign" if fault == "network" else network): {}},
            }
        }

    def run(image_id, key, args, *, options, detach):
        assert image_id == image and key == "postgres" and detach
        options_seen.extend(options)

    connect = MagicMock()
    connect.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = (
        160001,
    )
    migrate = MagicMock(return_value=b"")
    monkeypatch.setattr(engine, "docker", docker)
    monkeypatch.setattr(engine, "inspect", inspect)
    monkeypatch.setattr(engine, "run", run)
    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(harness, "command", migrate)
    if fault:
        with pytest.raises(AssertionError):
            harness.postgres(engine, "postgres@sha256:" + "c" * 64)
        connect.assert_not_called()
        migrate.assert_not_called()
        expected = (
            "create_bridge_network"
            if fault == "network_collision"
            else "verify_bridge_network"
            if fault == "internal"
            else "verify_loopback_binding"
        )
        assert engine.report["postgres_step"] == expected
        if fault == "network_collision":
            assert not engine.resources
    else:
        dsn = harness.postgres(engine, "postgres@sha256:" + "c" * 64)
        assert "@127.0.0.1:49152/workflow_test" in dsn
        connect.assert_called_once()
        migrate.assert_called_once()
        assert engine.report["postgres_step"] == "ready"
    if fault != "network_collision":
        create = next(c for c in calls if c[:2] == ("network", "create"))
        assert "--internal" not in create
        assert create[create.index("--driver") + 1] == "bridge"
    if options_seen:
        assert options_seen[options_seen.index("--publish") + 1] == "127.0.0.1::5432"
    assert "POSTGRES_PASSWORD" not in json.dumps(engine.report)


def test_build_refuses_existing_run_tag_before_mutation(tmp_path, monkeypatch):
    engine = harness.Engine(tmp_path, "shared-daemon")
    tag = f"wfc-e2e-{engine.run_id}:trusted-git"
    calls = []

    def docker(*args, **kwargs):
        calls.append(args)
        assert args[:2] == ("image", "ls")
        return tag.encode()

    monkeypatch.setattr(engine, "docker", docker)
    with pytest.raises(AssertionError, match="tag collision"):
        engine.build(tmp_path / "Dockerfile", tmp_path, "trusted-git")
    assert engine.resources == []
    assert len(calls) == 1


@pytest.mark.parametrize(
    "fault", [None, "parent-id", "parent-label", "parent-changed", "layers"]
)
def test_derived_build_uses_verified_local_tag_and_parent_layers(
    tmp_path, monkeypatch, fault
):
    engine = harness.Engine(tmp_path, "shared-daemon")
    base_tag = f"wfc-e2e-{engine.run_id}:trusted-git"
    derived_tag = f"wfc-e2e-{engine.run_id}:trusted-fixture"
    base_id = "sha256:" + "a" * 64
    derived_id = "sha256:" + "b" * 64
    base_layers = ["sha256:" + "c" * 64]
    item = engine.intent("image", base_tag)
    item["id"] = base_id
    calls = []
    built = False

    def docker(*args, **kwargs):
        nonlocal built
        calls.append(args)
        if args[:2] == ("image", "ls"):
            return base_tag.encode()
        if args[:2] == ("image", "inspect"):
            if args[2] == base_tag:
                data = {
                    "Id": "sha256:" + "d" * 64
                    if fault == "parent-id" or (built and fault == "parent-changed")
                    else base_id,
                    "Config": {
                        "Labels": {
                            harness.LABEL: "foreign"
                            if fault == "parent-label"
                            else engine.run_id
                        }
                    },
                    "RootFS": {"Layers": base_layers},
                }
            else:
                assert args[2] == derived_tag
                data = {
                    "Id": derived_id,
                    "Config": {"Labels": {harness.LABEL: engine.run_id}},
                    "RootFS": {
                        "Layers": ([] if fault == "layers" else base_layers)
                        + ["sha256:" + "e" * 64]
                    },
                }
            return json.dumps([data]).encode()
        assert args[0] == "build"
        assert "PRODUCTION_IMAGE=" + base_tag in args
        assert "PRODUCTION_IMAGE=" + base_id not in args
        built = True
        return b""

    monkeypatch.setattr(engine, "docker", docker)
    if fault:
        with pytest.raises(AssertionError):
            engine.build(
                tmp_path / "Dockerfile", tmp_path, "trusted-fixture", parent=base_id
            )
        if fault in ("parent-id", "parent-label"):
            assert not built
        else:
            assert engine.resources[-1]["id"] is None
    else:
        assert (
            engine.build(
                tmp_path / "Dockerfile", tmp_path, "trusted-fixture", parent=base_id
            )
            == derived_id
        )
        assert engine.resources[-1]["parent_id"] == base_id
        assert engine.resources[-1]["parent_tag"] == base_tag
        assert engine.resources[-1]["id"] == derived_id
    assert built == (fault not in ("parent-id", "parent-label"))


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
    assert removed == [("container", "rm", "-f", "a" * 64)]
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

    def reject(daemon_id):
        assert daemon_id == "isolated-daemon"
        raise RuntimeContractError("daemon identity changed")

    monkeypatch.setattr(fresh.sandbox, "_assert_daemon", reject)
    monkeypatch.setattr(fresh, "command", command)
    with pytest.raises(RuntimeContractError, match="identity changed"):
        method(engine, "volume", "create", "unsafe")
    assert calls == []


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
    monkeypatch.setattr(engine, "docker", lambda *args, **kwargs: b"")
    with pytest.raises(RuntimeError, match="before first launch"):
        with runtime.bind_engine(dispatch_id):
            raise RuntimeError("before first launch")
    journal = json.loads((tmp_path / "report.json").read_text())
    assert journal["dispatches"] == [dispatch_id]
    assert runtime.sandbox._engine_path(dispatch_id).exists()
    monkeypatch.setattr(engine, "docker", lambda *args, **kwargs: b"")
    assert not engine.cleanup()
    assert engine.report["terminal_state"] == "NOT VERIFIED"
    assert engine.report["retained_engine_pins"] == [
        f"fixture-fences/{dispatch_id}.engine"
    ]
    assert runtime.sandbox._engine_path(dispatch_id).exists()


@pytest.mark.parametrize(
    "kind", ["container", "volume", "network", "image", "worker-stage"]
)
def test_unsettled_create_retains_dependencies_despite_empty_inventory(
    tmp_path, monkeypatch, kind
):
    engine = harness.Engine(tmp_path, "isolated-daemon")
    dependency = engine.intent("container", "postgres-evidence")
    dependency["id"] = "d" * 64
    if kind == "worker-stage":
        uncertain = {"name": "my-wfc-uncertain-code", "id": None}
        engine.launches.append(uncertain)
    else:
        uncertain = engine.intent(kind, "create-timed-out")
    calls = []
    monkeypatch.setattr(
        engine, "docker", lambda *args, **kwargs: calls.append(args) or b""
    )
    assert not engine.cleanup()
    assert calls == []  # even querying empty inventory cannot settle the create
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["cleanup"] == report["terminal_state"] == "NOT VERIFIED"
    assert uncertain["name"] in report["uncertain_creates"]
    assert not dependency["cleaned"] and not uncertain.get("cleaned")
    assert dependency["name"] in report["retained_resource_names"]


def test_runner_returns_nonzero_for_unsettled_create(tmp_path, monkeypatch):
    # Exercise the real final status path; all Docker boundaries remain forbidden.
    with tempfile.TemporaryDirectory(
        prefix="wfc-e2e-regression-", dir="/var/tmp"
    ) as directory:
        scratch = Path(directory)
        sha = "a" * 40
        (scratch / "report.json").write_text(
            json.dumps(dict(source_sha=sha, status="NOT VERIFIED", owner_local=True))
        )
        monkeypatch.setattr(harness, "SOURCE", scratch / "source")
        monkeypatch.setattr(
            sys, "argv", ["harness", str(scratch), sha, "postgres@sha256:" + "b" * 64]
        )
        monkeypatch.setattr(harness.Engine, "preflight", lambda self: None)

        def timeout(engine):
            engine.intent("container", "create-timed-out")
            raise TimeoutError("create outcome unknown")

        monkeypatch.setattr(harness, "production_images", timeout)
        assert harness.main() == 1
        report = json.loads((scratch / "report.json").read_text())
        assert report["status"] == "FAIL"
        assert report["cleanup"] == "NOT VERIFIED"
        assert not report["resources"][0]["cleaned"]


@pytest.mark.parametrize("fixture_fails", [False, True])
def test_main_reuses_readonly_synthetic_pem_and_attributes_fixture_failure(
    monkeypatch, fixture_fails
):
    with tempfile.TemporaryDirectory(
        prefix="wfc-e2e-pem-regression-", dir="/var/tmp"
    ) as directory:
        scratch = Path(directory)
        source = scratch / "source"
        profile = source / "docker/coder-seccomp.json"
        profile.parent.mkdir(parents=True)
        profile.write_bytes((harness.SOURCE / "docker/coder-seccomp.json").read_bytes())
        sha = "a" * 40
        (scratch / "report.json").write_text(
            json.dumps(dict(source_sha=sha, status="NOT VERIFIED", owner_local=True))
        )
        monkeypatch.setattr(harness, "SOURCE", source)
        monkeypatch.setattr(
            sys, "argv", ["harness", str(scratch), sha, "postgres@sha256:" + "b" * 64]
        )
        monkeypatch.setattr(harness.Engine, "preflight", lambda self: None)
        monkeypatch.setattr(harness.Engine, "volume", lambda self: None)
        monkeypatch.setattr(harness.Engine, "cleanup", lambda self: True)
        monkeypatch.setattr(
            harness.Engine, "build", lambda self, recipe, context, key, **kw: key
        )
        monkeypatch.setattr(
            harness, "production_images", lambda engine: ("trusted", "runtime")
        )
        monkeypatch.setattr(harness, "seed_repository", lambda root: "c" * 40)
        monkeypatch.setattr(harness, "command", lambda *args, **kwargs: b"")
        monkeypatch.setattr(harness, "postgres", lambda engine, image: "fixture-dsn")
        observed = {}

        def production(engine, config):
            pem = Path(config["pem"])
            assert pem.read_text() == "SYNTHETIC FIXTURE ONLY - NOT A PRIVATE KEY\n"
            assert pem.stat().st_mode & 0o777 == 0o444
            observed.update(
                path=pem, inode=pem.stat().st_ino, mtime=pem.stat().st_mtime_ns
            )

        def fixture(engine, config, dsn, base):
            pem = Path(config["pem"])
            assert pem == observed["path"]
            assert pem.stat().st_ino == observed["inode"]
            assert pem.stat().st_mtime_ns == observed["mtime"]
            assert pem.stat().st_mode & 0o777 == 0o444
            observed["fixture_called"] = True
            if fixture_fails:
                raise PermissionError("synthetic failure")

        monkeypatch.setattr(harness, "production_stages", production)
        monkeypatch.setattr(harness, "run_cases", fixture)
        assert harness.main() == int(fixture_fails)
        report = json.loads((scratch / "report.json").read_text())
        assert observed["fixture_called"]
        assert report["checks"]["postgres"] == "PASS"
        assert report["checks"]["two_worker_fixture"] == (
            "FAIL" if fixture_fails else "PASS"
        )
        if fixture_fails:
            assert report["active_check"] == "two_worker_fixture"
            assert report["failure_type"] == "PermissionError"


def timeout_observation(**overrides):
    return dict(
        id="a" * 64,
        started_at=datetime.fromtimestamp(time.time() - 9, timezone.utc).isoformat(),
        observed_at=time.time(),
        startup_error="",
        oom_killed=False,
        running=True,
        exit_code=0,
        limit_seconds=9,
        **overrides,
    )


@pytest.mark.parametrize("running,exit_code", [(True, 0), (False, 124)])
def test_timeout_requires_acknowledged_running_or_timed_out_workload(
    tmp_path, running, exit_code
):
    marker = tmp_path / "started"
    marker.write_text("unique-token")
    observed = timeout_observation()
    observed.update(running=running, exit_code=exit_code)
    harness.verify_timeout(
        marker,
        "unique-token",
        observed,
        RuntimeExecutionError("bounded runtime failure"),
        9,
    )


@pytest.mark.parametrize(
    "fault",
    [
        "no-marker",
        "stale-marker",
        "no-container",
        "not-started",
        "startup-error",
        "oom",
        "exit-one",
        "too-early",
        "unrelated-error",
        "admission-delay",
    ],
)
def test_timeout_rejects_false_positives(tmp_path, fault):
    marker = tmp_path / "started"
    marker.write_text("unique-token" if fault != "stale-marker" else "old-token")
    observed, elapsed = timeout_observation(), 9
    error = RuntimeExecutionError("unrelated failure")
    if fault == "no-marker":
        marker.unlink()
    elif fault == "no-container":
        observed = {}
    elif fault == "not-started":
        observed["started_at"] = "0001-01-01T00:00:00Z"
    elif fault == "startup-error":
        observed["startup_error"] = "startup failed"
    elif fault == "oom":
        observed["oom_killed"] = True
    elif fault == "exit-one":
        observed.update(running=False, exit_code=1)
    elif fault == "too-early":
        elapsed = 0.01
    elif fault == "admission-delay":
        observed["started_at"] = datetime.fromtimestamp(
            observed["observed_at"] - 0.01, timezone.utc
        ).isoformat()
    elif fault == "unrelated-error":
        error = ValueError("prelaunch error")
    with pytest.raises(AssertionError):
        harness.verify_timeout(marker, "unique-token", observed, error, elapsed)


@pytest.mark.parametrize("fault", ["immediate-error", "slow-stop", "none"])
def test_production_timeout_and_stop_evidence(tmp_path, monkeypatch, fault):
    engine = harness.Engine(tmp_path, "isolated-daemon")
    clock, released = [0.0], []
    monkeypatch.setattr(
        harness, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0])
    )

    class Runtime:
        def run_stage(self, claim, stage, mode):
            if stage.name != "production-timeout":
                return b"SANDBOX_WRITE_ALLOWED_OUTSIDE_DENIED 1 passed"
            if fault == "immediate-error":
                raise RuntimeExecutionError("unrelated startup failure")
            token = (
                (stage / "test_fixture.py")
                .read_text()
                .split("write_text('")[1]
                .split("')")[0]
            )
            (stage / ".timeout-started").write_text(token)
            engine.report.setdefault("stages", {})[claim.dispatch_id] = [
                timeout_observation()
            ]
            clock[0] += 9
            raise RuntimeExecutionError("deadline reached")

        def stop(self, dispatch_id):
            clock[0] += 20 if fault == "slow-stop" and len(released) == 2 else 1

        def release_engine(self, dispatch_id):
            released.append(dispatch_id)

    monkeypatch.setattr(harness, "make_runtime", lambda *args: Runtime())
    if fault == "none":
        harness.production_stages(engine, {})
        assert engine.report["checks"]["production-timeout"]["status"] == "PASS"
        assert len(released) == 3
    else:
        with pytest.raises(AssertionError):
            harness.production_stages(engine, {})
        assert "production-timeout" not in engine.report["checks"]
        assert len(released) == 2


@pytest.mark.parametrize("observation_fails", [False, True])
def test_expired_dispatch_observes_stage_without_extending_execution(
    tmp_path, monkeypatch, observation_fails
):
    from unittest.mock import Mock

    from agent_workflow import budget
    from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime

    # Exercise the real ObservedRuntime, Engine.docker, and production budget
    # checks. Replace only the worker launch and OS subprocess boundary.
    fresh = load("deadline_harness", HERE / "harness.py")
    engine = fresh.Engine(tmp_path, "isolated-daemon")
    now = [1000.0]
    monkeypatch.setattr(budget.time, "time", lambda: now[0])
    claim = SimpleNamespace(dispatch_id="a" * 32)
    name = f"my-wfc-{claim.dispatch_id}-code"
    image = "sha256:" + "b" * 64
    original = RuntimeExecutionError("simulated runtime deadline")

    def launch(*args, **kwargs):
        now[0] = 1002.0
        raise original

    monkeypatch.setattr(DockerRuntime, "run_stage", launch)
    calls = []

    def subprocess_run(args, **kwargs):
        if now[0] > 1000:
            assert budget.operation_timeout(30) == 30
        else:
            assert 0 < budget.operation_timeout(30) <= 1
        assert args[:3] == ["docker", "--host", engine.host]
        calls.append(args[3:5])
        if args[3] == "info":
            output = b'"isolated-daemon" "linux" true true true true ["name=seccomp,profile=builtin"]'
        elif args[3:5] == ["container", "ls"]:
            if observation_fails and now[0] > 1000:
                raise subprocess.CalledProcessError(1, args)
            output = name.encode() if now[0] > 1000 else b""
        elif args[3:5] == ["volume", "inspect"]:
            output = json.dumps(
                [
                    {
                        "Name": engine.auth_volume,
                        "Driver": "local",
                        "Options": None,
                        "Labels": {
                            fresh.LABEL: engine.run_id,
                            fresh.PURPOSE_LABEL: "codex",
                        },
                    }
                ]
            ).encode()
        elif args[3:5] == ["container", "inspect"]:
            output = json.dumps(
                [
                    {
                        "Id": "c" * 64,
                        "Image": image,
                        "Name": "/" + name,
                        "Path": "python",
                        "Args": [
                            "-m",
                            "agent_workflow.workers.agent_runtime.interfaces.cli",
                            "code",
                        ],
                        "Config": {
                            "Labels": {"my-wfc.phase": "3.1"},
                            "User": "10001:10001",
                            "Env": ["WFC_RUNTIME_SECONDS=1"],
                        },
                        "HostConfig": {
                            "ReadonlyRootfs": True,
                            "CapDrop": ["ALL"],
                            "SecurityOpt": ["no-new-privileges:true"],
                            "NetworkMode": "bridge",
                        },
                        "Mounts": [
                            {
                                "Type": "bind",
                                "Destination": "/workspace",
                                "Source": str(tmp_path),
                            },
                            {
                                "Type": "volume",
                                "Destination": "/home/coder/.codex",
                                "Name": engine.auth_volume,
                            },
                        ],
                        "State": {
                            "StartedAt": "1970-01-01T00:16:40Z",
                            "Error": "",
                            "OOMKilled": False,
                            "ExitCode": 0,
                            "Running": True,
                        },
                    }
                ]
            ).encode()
        else:
            pytest.fail("unexpected Docker operation")
        return SimpleNamespace(stdout=output)

    monkeypatch.setattr(subprocess, "run", subprocess_run)
    item = engine.intent("volume", engine.auth_volume)
    item["id"] = engine.auth_volume
    controller = fresh.make_runtime(
        engine,
        {"agent_runtime_image_id": image},
        Mock(),
        lambda: True,
        tmp_path / "fences",
    )
    with budget.dispatch_budget(1001.0):
        with pytest.raises(RuntimeExecutionError) as caught:
            controller.run_stage(claim, tmp_path, "code")
        assert caught.value is original
        with pytest.raises(TimeoutError):
            budget.check_deadline()

    report = json.loads((tmp_path / "report.json").read_text())
    if observation_fails:
        assert report["launches"][0]["id"] is None
        assert report["launches"][0]["observation_error"] == "FixtureCommandError"
        assert not engine.cleanup()
        assert engine.report["cleanup"] == "NOT VERIFIED"
    else:
        assert report["launches"][0]["id"] == "c" * 64
        assert report["stages"][claim.dispatch_id][0]["running"] is True
    assert ["container", "ls"] in calls


def test_replay_check_snapshots_mutable_observation_count():
    observed = [{"stage": "code"}]

    class Replay:
        def execute(self, task_ids, timeout):
            observed.append({"stage": "publish"})
            return False

    with pytest.raises(AssertionError, match="launched a stage"):
        harness.refuse_replay(Replay(), "E2E", observed)
    assert len(observed) == 2


def test_existing_desktop_socket_still_requires_explicit_authorization(monkeypatch):
    args = [
        "runner",
        "--expected-head",
        "a" * 40,
        "--docker-host",
        "unix:///var/run/docker.sock",
        "--postgres-image",
        "postgres@sha256:" + "b" * 64,
    ]
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(runner, "git", forbidden)
    with pytest.raises(SystemExit):
        runner.main()
    monkeypatch.setattr(sys, "argv", [*args, "--authorize-local-e2e"])
    calls = []
    monkeypatch.setattr(runner, "git", lambda *args: calls.append(args) or b" M dirty")
    with pytest.raises(SystemExit):
        runner.main()
    assert calls == [("status", "--porcelain", "--untracked-files=normal")]


def test_synthetic_volume_created_with_both_labels_and_rechecked(tmp_path, monkeypatch):
    engine = harness.Engine(tmp_path, "shared")
    calls = []
    metadata = {
        "Name": engine.auth_volume,
        "Driver": "local",
        "Options": None,
        "Labels": {harness.LABEL: engine.run_id, harness.PURPOSE_LABEL: "codex"},
    }

    def docker(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("volume", "ls"):
            return b"techlead-review-poc_codex_auth\nforeign\n"
        if args[:2] == ("volume", "inspect"):
            return json.dumps([metadata]).encode()
        return engine.auth_volume.encode()

    monkeypatch.setattr(engine, "docker", docker)
    engine.volume()
    assert calls[1] == (
        "volume",
        "create",
        "--label",
        f"{harness.LABEL}={engine.run_id}",
        "--label",
        f"{harness.PURPOSE_LABEL}=codex",
        engine.auth_volume,
    )
    assert calls[2] == ("volume", "inspect", engine.auth_volume)
    assert engine.resources[0]["id"] == engine.auth_volume
    metadata["Labels"][harness.PURPOSE_LABEL] = "foreign"
    with pytest.raises(AssertionError, match="metadata"):
        engine.owned(engine.resources[0], metadata)


@pytest.mark.parametrize(
    "name",
    ["my-wfc-{id}-code", "my-wfc-{id}-publish", "my-wfc-sandbox-{id}-code-" + "b" * 32],
)
def test_dispatch_collisions_refuse_without_foreign_inspection(
    tmp_path, monkeypatch, name
):
    from unittest.mock import Mock

    from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime

    engine = harness.Engine(tmp_path, "shared")
    dispatch_id = "a" * 32
    engine.dispatches.append(dispatch_id)
    name = name.format(id=dispatch_id)
    calls = []
    monkeypatch.setattr(
        engine, "docker", lambda *args, **kwargs: calls.append(args) or name.encode()
    )
    runtime = harness.make_runtime(
        engine, {}, Mock(), lambda: True, tmp_path / "fences"
    )
    stop = Mock()
    monkeypatch.setattr(DockerRuntime, "stop", stop)
    with pytest.raises(AssertionError):
        runtime.stop(dispatch_id)
    with pytest.raises(AssertionError):
        runtime.reconcile(dispatch_id)
    with pytest.raises(AssertionError):
        runtime.bind_engine(dispatch_id)
    with pytest.raises(AssertionError):
        runtime.run_stage(SimpleNamespace(dispatch_id=dispatch_id), tmp_path, "code")
    stop.assert_not_called()
    assert all(call[:2] == ("container", "ls") for call in calls)
    assert engine.launches == []


def test_worker_changed_id_blocks_stop_and_keeps_dependencies(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime

    engine = harness.Engine(tmp_path, "shared")
    dispatch_id = "a" * 32
    engine.dispatches.append(dispatch_id)
    name = f"my-wfc-{dispatch_id}-test"
    engine.launches.append({"name": name, "id": "b" * 64, "workspace": str(tmp_path)})
    calls = []

    def docker(*args, **kwargs):
        calls.append(args)
        return (
            json.dumps([{"Id": "c" * 64}]).encode()
            if args[1] == "inspect"
            else name.encode()
        )

    monkeypatch.setattr(engine, "docker", docker)
    runtime = harness.make_runtime(
        engine, {}, Mock(), lambda: True, tmp_path / "fences"
    )
    stop = Mock()
    monkeypatch.setattr(DockerRuntime, "stop", stop)
    with pytest.raises(AssertionError, match="identity changed"):
        runtime.stop(dispatch_id)
    stop.assert_not_called()
    assert not any("rm" in call for call in calls)


@pytest.mark.parametrize(
    "fault", [None, "image", "workspace", "stage", "label", "user"]
)
def test_recovery_rechecks_stage_ownership_without_rewriting_evidence(
    tmp_path, monkeypatch, fault
):
    from unittest.mock import Mock

    engine = harness.Engine(tmp_path, "shared")
    dispatch_id = "a" * 32
    name = f"my-wfc-{dispatch_id}-test"
    image = "sha256:" + "b" * 64
    engine.dispatches.append(dispatch_id)
    engine.launches.append({"name": name, "id": "c" * 64, "workspace": str(tmp_path)})
    metadata = {
        "Id": "c" * 64,
        "Name": "/" + name,
        "Image": image,
        "Path": "python",
        "Args": ["-m", "agent_workflow.workers.agent_runtime.interfaces.cli", "test"],
        "Config": {"User": "10001:10001", "Labels": {"my-wfc.phase": "3.1"}},
        "HostConfig": {
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "NetworkMode": "none",
        },
        "Mounts": [
            {"Type": "bind", "Source": str(tmp_path), "Destination": "/workspace"}
        ],
    }
    if fault == "image":
        metadata["Image"] = "sha256:" + "d" * 64
    if fault == "workspace":
        metadata["Mounts"][0]["Source"] = "/foreign"
    if fault == "stage":
        metadata["Args"][-1] = "code"
    if fault == "label":
        metadata["Config"]["Labels"] = {}
    if fault == "user":
        metadata["Config"]["User"] = "0:0"
    calls = []

    def docker(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("container", "ls"):
            return (name + "\nforeign\nCommander\n").encode()
        assert args == ("container", "inspect", name)
        return json.dumps([metadata]).encode()

    monkeypatch.setattr(engine, "docker", docker)
    runtime = harness.make_runtime(
        engine,
        {"agent_runtime_image_id": image},
        Mock(),
        lambda: True,
        tmp_path / "fences",
    )
    before = json.dumps(engine.report, sort_keys=True)
    if fault:
        with pytest.raises(AssertionError):
            harness.guard_dispatch(engine, runtime, dispatch_id)
    else:
        harness.guard_dispatch(engine, runtime, dispatch_id)
    assert json.dumps(engine.report, sort_keys=True) == before
    assert (
        len(calls) == 2
    )  # no foreign inspect or mutation, and no appended observations


def test_code_rechecks_synthetic_volume_ownership_before_launch(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime

    engine = harness.Engine(tmp_path, "shared")
    item = engine.intent("volume", engine.auth_volume)
    item["id"] = engine.auth_volume
    calls = []

    def docker(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("container", "ls"):
            return b"foreign\n"
        assert args == ("volume", "inspect", engine.auth_volume)
        return json.dumps(
            [
                {
                    "Name": engine.auth_volume,
                    "Driver": "local",
                    "Options": None,
                    "Labels": {
                        harness.LABEL: "another-run",
                        harness.PURPOSE_LABEL: "codex",
                    },
                }
            ]
        ).encode()

    monkeypatch.setattr(engine, "docker", docker)
    launch = Mock()
    monkeypatch.setattr(DockerRuntime, "run_stage", launch)
    runtime = harness.make_runtime(
        engine, {}, Mock(), lambda: True, tmp_path / "fences"
    )
    with pytest.raises(AssertionError, match="foreign resource"):
        runtime.run_stage(SimpleNamespace(dispatch_id="a" * 32), tmp_path, "code")
    launch.assert_not_called()
    assert engine.launches == []
    assert item["cleaned"] is False


@pytest.fixture
def published_fixture_recovery(monkeypatch):
    monkeypatch.setitem(sys.modules, "harness", harness)
    recovery = load("e2e_recover", HERE / "recover.py")
    with tempfile.TemporaryDirectory(
        prefix="wfc-e2e-recovery-test-", dir="/var/tmp"
    ) as directory:
        scratch = Path(directory)
        run_id = "a" * 32
        ids = [str(i) * 32 for i in range(1, 5)]
        dispatch_id = ids[-1]
        prefix = "wfc-e2e-" + run_id
        auth = "agent-workflow-codex-auth-e2e-" + run_id
        resources = [
            {"kind": kind, "name": name, "id": "b" * 64, "cleaned": False}
            for kind, name in (
                *[
                    ("image", prefix + ":" + key)
                    for key in (
                        "trusted-git",
                        "agent-runtime",
                        "trusted-fixture",
                        "runtime-fixture",
                    )
                ],
                *[
                    ("container", prefix + "-" + key)
                    for key in (
                        "trusted-git-conformance",
                        "agent-runtime-conformance",
                        "postgres",
                    )
                ],
                ("network", prefix + "-pg"),
                ("volume", auth),
            )
        ]
        stages, launches = {}, []
        for d, modes in zip(
            ids,
            (("probe",), ("test",), ("test",), ("prepare", "code", "test", "publish")),
            strict=True,
        ):
            stages[d] = []
            for mode in modes:
                stage = scratch / d / mode
                stage.mkdir(parents=True)
                identifier = f"{len(launches) + 1:x}" * 64
                stages[d].append(
                    dict(
                        stage=mode,
                        id=identifier,
                        isolation="PASS",
                        running=False,
                        exit_code=124 if d == ids[2] else 0,
                        startup_error="",
                        oom_killed=False,
                    )
                )
                launches.append(
                    dict(name=f"my-wfc-{d}-{mode}", id=identifier, workspace=str(stage))
                )
        report = dict(
            run_id=run_id,
            auth_volume=auth,
            owner_local=True,
            source_sha="c" * 40,
            docker_host="unix:///var/tmp/fixture-only/docker.sock",
            daemon_id="fixture-daemon",
            status="FAIL",
            failure_type="TimeoutError",
            active_check="success",
            checks={
                "postgres": "PASS",
                "success": "FAIL",
                **{
                    "production-" + mode: {"status": "PASS"}
                    for mode in ("probe", "test", "timeout")
                },
            },
            cleanup="NOT VERIFIED",
            terminal_state="NOT VERIFIED",
            uncertain_creates=[],
            dispatches=ids,
            stages=stages,
            launches=launches,
            resources=resources,
            retained_engine_pins=[f"fixture-fences/{dispatch_id}.engine"],
            active_stage={"dispatch_id": dispatch_id, "stage": "publish"},
        )
        path = scratch / "report.json"
        path.write_text(json.dumps(report))
        yield recovery, scratch, report, dispatch_id


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "source",
        "daemon_host",
        "uncertain",
        "missing_launch",
        "already_attempted",
        "foreign_resource",
        "unsafe_workspace",
    ],
)
def test_recovery_restores_only_confirmed_failed_fixture(
    published_fixture_recovery, fault
):
    recovery, scratch, report, dispatch_id = published_fixture_recovery
    if fault == "source":
        report["source_sha"] = "d" * 40
    elif fault == "daemon_host":
        report["docker_host"] = "unix:///foreign.sock"
    elif fault == "uncertain":
        report["uncertain_creates"] = ["unknown"]
    elif fault == "missing_launch":
        report["launches"].pop()
    elif fault == "already_attempted":
        report["recovery_outcome"] = {"status": "NOT VERIFIED"}
    elif fault == "foreign_resource":
        report["resources"][0]["name"] = "foreign"
    elif fault == "unsafe_workspace":
        report["launches"][0]["workspace"] = "/var/tmp"
    path = scratch / "report.json"
    path.write_text(json.dumps(report))
    before = path.read_bytes()
    if fault:
        with pytest.raises(AssertionError):
            recovery.restore(scratch, "c" * 40)
    else:
        engine, recovered = recovery.restore(scratch, "c" * 40)
        assert recovered == dispatch_id
        assert engine.report == report
        assert engine.resources is engine.report["resources"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("fault", [None, "receipt", "git", "parent"])
def test_recovery_requires_owner_confirmed_publication(
    published_fixture_recovery, monkeypatch, fault
):
    recovery, scratch, report, dispatch_id = published_fixture_recovery
    engine, _ = recovery.restore(scratch, "c" * 40)
    stage = scratch / "E2E-success/.runtime/dispatch" / dispatch_id
    remote = stage / "remote.git"
    remote.mkdir(parents=True)
    head, base = "d" * 40, "e" * 40
    receipt = dict(
        task_id="E2E-success",
        repository="builacviet/agent-workflow",
        branch="codex/E2E-success",
        pr_url="https://github.com/builacviet/agent-workflow/pull/1",
        head_sha="f" * 40 if fault == "receipt" else head,
        base_sha=base,
        input_sha=base,
    )
    (stage / "result.json").write_text(json.dumps(receipt))

    def git(args):
        assert args[-2] == "rev-parse"
        return (
            ("f" * 40 if fault == "git" else head)
            if args[-1].startswith("refs/")
            else ("f" * 40 if fault == "parent" else base)
        ).encode()

    monkeypatch.setattr(recovery, "command", git)
    if fault:
        with pytest.raises(AssertionError):
            recovery.verify_publication(engine, dispatch_id, head)
    else:
        assert recovery.verify_publication(engine, dispatch_id, head) == receipt


@pytest.mark.parametrize("fault", [None, "state", "pin", "reconcile"])
def test_recovery_reconciles_before_acknowledge_and_release(
    published_fixture_recovery, monkeypatch, fault
):
    from unittest.mock import MagicMock

    recovery, scratch, report, dispatch_id = published_fixture_recovery
    engine, _ = recovery.restore(scratch, "c" * 40)
    engine.report["derived_images"] = dict(
        trusted_git="trusted", agent_runtime="runtime"
    )
    (scratch / "synthetic.pem").write_text("fixture only")
    receipt = {"input_sha": "e" * 40, "head_sha": "d" * 40}
    factory, ledger, leadership, runtime = (MagicMock() for _ in range(4))
    factory_provider = MagicMock()
    factory_provider.open.return_value.__enter__.return_value = factory
    monkeypatch.setattr(recovery, "PostgresFactory", factory_provider)
    monkeypatch.setattr(recovery, "PostgresDispatchLedger", lambda *a, **kw: ledger)
    monkeypatch.setattr(recovery, "PostgresLeadershipLock", lambda *a: leadership)
    monkeypatch.setattr(recovery, "runtime_config", lambda *a, **kw: {})
    monkeypatch.setattr(recovery, "make_runtime", lambda *a: runtime)
    monkeypatch.setattr(engine, "inventory", lambda kind: [])
    connection = factory.transaction.return_value.__enter__.return_value
    connection.execute.return_value.all.return_value = [
        (
            dispatch_id,
            "E2E-success",
            "ACTIVE" if fault == "state" else "BLOCKED",
            1,
            receipt["input_sha"],
            None,
            "dev",
            "code",
            1,
            2,
            "fixture-app",
            123,
            None,
        )
    ]
    connection.execute.return_value.one.return_value = ("ACKNOWLEDGED", None)
    leadership.try_acquire.return_value = True
    leadership.is_held.return_value = True
    ledger.is_pre_launch.return_value = False
    runtime.sandbox.recovery_engine.return_value = (
        engine.host,
        "foreign" if fault == "pin" else engine.daemon_id,
    )
    calls = []

    def stop(d):
        assert d == dispatch_id
        assert (
            json.loads((scratch / "report.json").read_text())["recovery_outcome"][
                "status"
            ]
            == "NOT VERIFIED"
        )
        calls.append("reconcile")
        if fault == "reconcile":
            raise RuntimeError("stop unconfirmed")

    runtime.reconcile.side_effect = stop
    ledger.acknowledge.side_effect = lambda d: calls.append("ack")
    runtime.release_engine.side_effect = lambda d: calls.append("release")
    if fault:
        with pytest.raises((AssertionError, RuntimeError)):
            recovery.reconcile(
                engine,
                dispatch_id,
                "postgresql+psycopg://fixture:fixture@127.0.0.1:5432/workflow_test",
                receipt,
            )
        assert calls == (["reconcile"] if fault == "reconcile" else [])
    else:
        recovery.reconcile(
            engine,
            dispatch_id,
            "postgresql+psycopg://fixture:fixture@127.0.0.1:5432/workflow_test",
            receipt,
        )
        assert calls == ["reconcile", "ack", "release"]
        assert engine.report["status"] == "FAIL"
        assert engine.report["recovery_outcome"]["dispatch_status"] == "ACKNOWLEDGED"
    leadership.release.assert_called_once()
