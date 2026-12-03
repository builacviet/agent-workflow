"""Owner-only fixture harness. No Docker operations occur at import time.

Production adapters retain their launch policy; the subclass journals and observes launches.
All external service ports in the derived images are explicitly synthetic.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from agent_workflow.budget import cleanup_budget
from agent_workflow.infrastructure.runtime import sandbox

SOURCE = Path(__file__).resolve().parents[3]
PURPOSE_LABEL = "org.agent-workflow.credential"
LABEL = "org.agent-workflow.e2e.run"
CASES = (
    "success",
    "failed-code",
    "failed-test",
    "timeout",
    "stale-result",
    "mismatched-result",
)


class FixtureCommandError(RuntimeError):
    """Bounded nonsecret diagnostics; never retain argv or raw subprocess output."""

    def __init__(self, reason: str, **details):
        super().__init__("bounded fixture command failed; output withheld")
        self.diagnostic = {"reason": reason, **details}


def command(
    args: list[str], *, cwd: Path | None = None, timeout: int = 30, env=None
) -> bytes:
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            env=env,
            capture_output=True,
            check=True,
            timeout=timeout,
        ).stdout
    except subprocess.TimeoutExpired:
        raise FixtureCommandError("timeout", timeout_seconds=timeout) from None
    except subprocess.CalledProcessError as error:
        # Classify only fixed error markers; never copy arbitrary output to report.
        stderr = (error.stderr or b"").lower()
        reason = "nonzero_exit"
        if b"permission denied" in stderr:
            reason = "permission_denied"
        elif b"no such file or directory" in stderr:
            reason = "missing_path"
        elif b"no such host" in stderr or b"network is unreachable" in stderr:
            reason = "network_resolution_or_connectivity"
        elif b"manifest unknown" in stderr:
            reason = "image_manifest_unavailable"
        raise FixtureCommandError(reason, exit_code=error.returncode) from None
    except OSError as error:
        raise FixtureCommandError("os_error", errno=error.errno) from None
    except subprocess.SubprocessError:
        raise FixtureCommandError("subprocess_error") from None


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise AssertionError(reason)


class Engine:
    def __init__(
        self, scratch: Path, daemon_id: str | None, *, source_sha: str | None = None
    ):
        self.scratch, self.daemon_id = scratch, daemon_id
        self.host = os.environ.get("DOCKER_HOST", "")
        self.run_id = uuid.uuid4().hex
        self.auth_volume = f"agent-workflow-codex-auth-e2e-{self.run_id}"
        self.resources: list[dict] = []
        self.dispatches: list[str] = []
        self.launches: list[dict] = []
        # One atomic report is also the recovery journal; no duplicated documents.
        self.report = dict(
            status="NOT VERIFIED",
            owner_local=True,
            source_sha=source_sha,
            daemon_id=daemon_id,
            docker_host=self.host,
            run_id=self.run_id,
            auth_volume=self.auth_volume,
            resources=self.resources,
            dispatches=self.dispatches,
            launches=self.launches,
            checks={},
            production_images={},
            derived_images={},
            live_services="NOT VERIFIED",
            cleanup="NOT VERIFIED",
        )
        self.save()

    def save(self):
        temporary = self.scratch / "report.tmp"
        temporary.write_text(json.dumps(self.report, indent=2) + "\n")
        temporary.replace(self.scratch / "report.json")

    def docker(self, *args: str, timeout=30) -> bytes:
        # Reuse production endpoint binding, capability/identity validation and
        # environment filtering; only long build/pull timeouts are fixture-owned.
        with sandbox._bind_host(self.host):
            sandbox._assert_daemon(self.daemon_id)
            argv, env = sandbox._docker_invocation(["docker", *args])
            try:
                return command(argv, env=env, timeout=timeout)
            except FixtureCommandError as error:
                error.diagnostic["operation"] = (
                    args[0]
                    if args[0]
                    in {
                        "build",
                        "pull",
                        "create",
                        "start",
                        "image",
                        "volume",
                        "network",
                        "container",
                    }
                    else "docker_command"
                )
                raise

    def preflight(self):
        detected = sandbox._require_engine()
        require(
            self.daemon_id in (None, detected), "production engine admission failed"
        )
        self.daemon_id = detected
        self.report["daemon_id"] = detected
        self.save()
        # Trusted shared daemon: foreign inventory is allowed and never inspected.
        self.report["checks"]["preflight"] = "PASS"
        self.save()

    def intent(self, kind: str, name: str) -> dict:
        item = {"kind": kind, "name": name, "id": None, "cleaned": False}
        self.resources.append(item)
        self.save()
        return item

    def inspect(self, kind: str, name: str) -> dict:
        rows = json.loads(self.docker(kind, "inspect", name))
        require(len(rows) == 1, "ambiguous resource identity")
        return rows[0]

    def owned(self, item: dict, metadata: dict):
        labels = metadata.get("Labels") or metadata.get("Config", {}).get("Labels", {})
        require(labels.get(LABEL) == self.run_id, "foreign resource; retain and stop")
        if item["kind"] == "volume":
            require(
                item["name"] == self.auth_volume
                and metadata.get("Name") == self.auth_volume
                and metadata.get("Driver") == "local"
                and metadata.get("Options") in (None, {})
                and labels.get(PURPOSE_LABEL) == "codex",
                "synthetic credential volume metadata differs",
            )
        actual = metadata.get("Id", metadata.get("Name"))
        require(item["id"] is None or actual == item["id"], "resource identity changed")
        return actual

    def volume(self):
        # Recheck immediately before create; never use Docker's implicit volume creation.
        require(
            self.auth_volume
            not in self.docker("volume", "ls", "-q").decode().splitlines(),
            "OAuth volume appeared",
        )
        item = self.intent("volume", self.auth_volume)
        self.docker(
            "volume",
            "create",
            "--label",
            f"{LABEL}={self.run_id}",
            "--label",
            f"{PURPOSE_LABEL}=codex",
            self.auth_volume,
        )
        item["id"] = self.owned(item, self.inspect("volume", self.auth_volume))
        self.save()

    def build(
        self, recipe: Path, context: Path, key: str, *, parent: str | None = None
    ) -> str:
        tag = f"wfc-e2e-{self.run_id}:{key}"
        require(tag not in self.inventory("image"), "image tag collision")
        # BuildKit resolves FROM by image reference, not local config ID.
        # Only an already acknowledged run-owned image may supply that tag.
        base = None
        base_layers = []
        if parent is not None:
            matches = [
                item
                for item in self.resources
                if item["kind"] == "image"
                and item["id"] == parent
                and not item["cleaned"]
            ]
            require(len(matches) == 1, "unacknowledged parent image")
            base = matches[0]
            metadata = self.inspect("image", base["name"])
            self.owned(base, metadata)
            base_layers = metadata.get("RootFS", {}).get("Layers")
            require(
                isinstance(base_layers, list) and bool(base_layers),
                "parent image layers unavailable",
            )
        item = self.intent("image", tag)
        if base is not None:
            item.update(parent_id=parent, parent_tag=base["name"])
            self.save()
        args = [
            "build",
            "--label",
            f"{LABEL}={self.run_id}",
            "-t",
            tag,
            "-f",
            str(recipe),
        ]
        if base is not None:
            args += ["--build-arg", "PRODUCTION_IMAGE=" + base["name"]]
        self.docker(*args, str(context), timeout=900)
        metadata = self.inspect("image", tag)
        identifier = self.owned(item, metadata)
        require(
            bool(re.fullmatch(r"sha256:[a-f0-9]{64}", identifier)),
            "invalid built image ID",
        )
        if base is not None:
            self.owned(base, self.inspect("image", base["name"]))
            layers = metadata.get("RootFS", {}).get("Layers")
            require(
                isinstance(layers, list)
                and len(layers) > len(base_layers)
                and layers[: len(base_layers)] == base_layers,
                "derived image parent layers differ",
            )
        item["id"] = identifier
        self.save()
        return identifier

    def run(
        self,
        image: str,
        key: str,
        args: list[str],
        *,
        options=(),
        detach=False,
        timeout=30,
    ) -> bytes:
        """Acknowledge create by immutable ID BEFORE starting, avoiding run ambiguity."""
        item = self.intent("container", f"wfc-e2e-{self.run_id}-{key}")
        identifier = (
            self.docker(
                "create",
                "--name",
                item["name"],
                "--label",
                f"{LABEL}={self.run_id}",
                "--pull=never",
                *options,
                image,
                *args,
            )
            .decode()
            .strip()
        )
        require(
            bool(re.fullmatch(r"[a-f0-9]{64}", identifier)), "create ID not confirmed"
        )
        item["id"] = identifier
        self.save()
        self.owned(item, self.inspect("container", identifier))
        return self.docker(
            "start", *(() if detach else ("-a",)), identifier, timeout=timeout
        )

    def inventory(self, kind: str) -> list[str]:
        argv = {
            "container": ("container", "ls", "-a", "--format", "{{.Names}}"),
            "volume": ("volume", "ls", "--format", "{{.Name}}"),
            "network": ("network", "ls", "--format", "{{.Name}}"),
            "image": ("image", "ls", "--format", "{{.Repository}}:{{.Tag}}"),
        }[kind]
        return self.docker(*argv).decode().splitlines()

    def cleanup(self):
        # An empty inventory cannot settle a timed-out create: it may arrive later.
        # Keep ALL dependencies (including PG evidence) until Owner reconciliation.
        pending = [
            item["name"]
            for item in (*self.resources, *self.launches)
            if item["id"] is None and not item.get("cleaned")
        ]
        pins = [
            str(path.relative_to(self.scratch))
            for folder in ("production-fences", "fixture-fences")
            for dispatch_id in self.dispatches
            if (path := self.scratch / folder / (dispatch_id + ".engine")).exists()
        ]
        self.report.update(
            uncertain_creates=pending,
            retained_engine_pins=pins,
            cleanup="NOT VERIFIED",
            terminal_state="NOT VERIFIED",
        )
        self.save()
        try:
            require(not pending and not pins, "unsettled effects; retain dependencies")
            existing = (
                self.docker("container", "ls", "-aq", "--no-trunc")
                .decode()
                .splitlines()
            )
            require(
                not any(item["id"] in existing for item in self.launches),
                "runtime stop unconfirmed",
            )
            for item in reversed(self.resources):
                if item["cleaned"]:
                    continue
                kind, name = item["kind"], item["name"]
                if name in self.inventory(kind):
                    self.owned(item, self.inspect(kind, name))
                    self.docker(
                        kind,
                        "rm",
                        *(("-f",) if kind == "container" else ()),
                        item["id"] if kind == "container" else name,
                    )
                    require(
                        name not in self.inventory(kind), "resource cleanup unconfirmed"
                    )
                item["cleaned"] = True  # only an acknowledged create can reach here
                self.save()
            self.report.update(cleanup="PASS", terminal_state="PASS")
            return True
        except Exception:
            # Stop at the first failure: do not remove dependencies of uncertain work.
            return False
        finally:
            self.report["retained_resource_names"] = [
                item["name"] for item in self.resources if not item["cleaned"]
            ]
            self.save()


def seed_repository(root: Path) -> str:
    root.mkdir()
    (root / "answer.py").write_text("ANSWER = 0\n")
    (root / "test_answer.py").write_text(
        "from answer import ANSWER\n\ndef test_answer():\n    assert ANSWER == 42\n"
    )
    env = dict(
        os.environ,
        GIT_AUTHOR_DATE="2000-01-01T00:00:00Z",
        GIT_COMMITTER_DATE="2000-01-01T00:00:00Z",
    )
    for args in (
        ("init", "-b", "codex/fixture"),
        ("add", "answer.py", "test_answer.py"),
        (
            "-c",
            "user.name=fixture[bot]",
            "-c",
            "user.email=fixture@invalid.example",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            "fixture seed",
        ),
    ):
        command(["git", "-C", str(root), *args], env=env)
    return command(["git", "-C", str(root), "rev-parse", "HEAD"]).decode().strip()


def production_images(engine: Engine) -> tuple[str, str]:
    from agent_workflow.infrastructure.runtime.sandbox import (
        SandboxPolicy,
        _local_image,
        docker_security_args,
    )

    pins = []
    for key, module, interpreter, other in (
        (
            "trusted-git",
            "agent_workflow.workers.trusted_git.cli",
            "python3",
            "agent_runtime",
        ),
        (
            "agent-runtime",
            "agent_workflow.workers.agent_runtime.interfaces.cli",
            "python",
            "trusted_git",
        ),
    ):
        image = engine.build(SOURCE / f"docker/{key}.Dockerfile", SOURCE, key)
        config = engine.inspect("image", image)["Config"]
        require(
            _local_image(image, builtin_worker=True) == image,
            "production image admission differs",
        )
        require(
            config["Entrypoint"] == [interpreter, "-m", module]
            and config["User"] == "10001:10001"
            and config["WorkingDir"] == "/workspace",
            "production entrypoint/user/workdir differs",
        )
        # One offline conformance process per actual image, instead of several
        # separately managed import/tooling/version/invalid-entrypoint containers.
        script = f"""
import importlib, pathlib, shutil, subprocess, sys
root = pathlib.Path('/opt/worker-src')
files = list(root.rglob('*.py'))
assert files and not pathlib.Path('/opt/fixture').exists()
assert not any('{other}' in str(p) or '/database/' in str(p) or '/controller' in str(p) for p in files)
for path in files:
    parts = path.relative_to(root).with_suffix('').parts
    importlib.import_module('.'.join(parts[:-1] if path.name == '__init__.py' else parts))
assert subprocess.run([sys.executable, '-m', '{module}', 'invalid-stage'], capture_output=True, timeout=10).returncode != 0
if '{key}' == 'agent-runtime':
    assert subprocess.run(['codex', '--version'], capture_output=True, check=True, timeout=10).stdout.strip() == b'codex-cli 0.161.0'
else:
    assert not any(shutil.which(p) for p in ('node', 'npm', 'codex', 'pytest'))
"""
        engine.run(
            image,
            key + "-conformance",
            ["-c", script],
            options=[
                *docker_security_args(SandboxPolicy()),
                "--network=none",
                "--entrypoint",
                interpreter,
            ],
        )
        engine.report["production_images"][key] = {
            "id": image,
            "entrypoint_contents": "PASS",
        }
        pins.append(image)
        engine.save()
    require(pins[0] != pins[1], "worker image IDs must be distinct")
    return tuple(pins)


def postgres(engine: Engine, reference: str) -> str:
    def step(name: str) -> None:
        engine.report["postgres_step"] = name
        engine.save()

    step("pull_image")
    engine.docker("pull", reference, timeout=300)
    image = engine.inspect("image", reference)["Id"]
    engine.report["postgres_image_id"] = image
    password = uuid.uuid4().hex  # disposable fixture only; never written to reports
    name = f"wfc-e2e-{engine.run_id}-postgres"
    network_name = f"wfc-e2e-{engine.run_id}-pg"
    step("create_bridge_network")
    require(
        network_name not in engine.inventory("network"), "PG network name collision"
    )
    network = engine.intent("network", network_name)
    engine.docker(
        "network",
        "create",
        "--driver",
        "bridge",
        "--label",
        f"{LABEL}={engine.run_id}",
        network_name,
    )
    metadata = engine.inspect("network", network_name)
    network["id"] = engine.owned(network, metadata)
    step("verify_bridge_network")
    require(
        metadata.get("Driver") == "bridge" and metadata.get("Internal") is False,
        "PG network must be a non-internal bridge",
    )
    step("start_postgres")
    engine.run(
        image,
        "postgres",
        [],
        options=[
            "--network",
            network_name,
            "--publish",
            "127.0.0.1::5432",
            "--env",
            "POSTGRES_USER=fixture",
            "--env",
            "POSTGRES_DB=workflow_test",
            "--env",
            "POSTGRES_PASSWORD=" + password,
            "--tmpfs",
            "/var/lib/postgresql/data:rw,nosuid,nodev,size=512m",
        ],
        detach=True,
    )
    step("verify_loopback_binding")
    metadata = engine.inspect("container", name)
    settings = metadata["NetworkSettings"]
    require(
        set(settings.get("Networks", {})) == {network_name},
        "PG container network differs",
    )
    bindings = (settings.get("Ports") or {}).get("5432/tcp")
    require(
        isinstance(bindings, list) and len(bindings) == 1,
        "PG port binding is missing or ambiguous",
    )
    binding = bindings[0]
    require(
        isinstance(binding, dict) and binding.get("HostIp") == "127.0.0.1",
        "PG port is not private loopback",
    )
    port = binding.get("HostPort")
    require(
        isinstance(port, str)
        and port.isascii()
        and port.isdecimal()
        and 1 <= int(port) <= 65535,
        "PG host port is invalid",
    )
    dsn = f"postgresql+psycopg://fixture:{password}@127.0.0.1:{port}/workflow_test"
    import psycopg

    step("wait_for_postgres")
    for attempt in range(30):
        try:
            with psycopg.connect(
                dsn.replace("postgresql+psycopg:", "postgresql:"), connect_timeout=2
            ) as connection:
                version = int(
                    connection.execute("SHOW server_version_num").fetchone()[0]
                )
            step("verify_server_version")
            require(160000 <= version < 170000, "fixture requires PostgreSQL 16")
            break
        except psycopg.OperationalError:
            if attempt == 29:
                raise RuntimeError(
                    "disposable PostgreSQL readiness timed out"
                ) from None
            time.sleep(1)
    step("migrate_schema")
    env = dict(os.environ, PG_MIGRATOR_DSN=dsn)
    command(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=SOURCE,
        env=env,
        timeout=60,
    )
    step("ready")
    return dsn


def runtime_config(engine: Engine, trusted: str, runtime: str, *, pem: Path) -> dict:
    profile = SOURCE / "docker/coder-seccomp.json"
    return {
        "trusted_git_image_id": trusted,
        "agent_runtime_image_id": runtime,
        "app_id": 1,
        "installation_id": 2,
        "app_slug": "fixture-app",
        "bot_id": 123,
        "pem": str(pem),
        "codex_auth_volume": engine.auth_volume,
        "runtime": "codex",
        "model": "gpt-6.1-sol",
        "seccomp_profile": str(profile),
        "seccomp_sha256": hashlib.sha256(profile.read_bytes()).hexdigest(),
        "tasks": {},
    }


def observe_stage(
    engine: Engine, runtime, claim, stage: Path, mode: str, *, metadata=None
):
    name = f"my-wfc-{claim.dispatch_id}-{mode}"
    if metadata is None and name not in engine.inventory("container"):
        return
    data = engine.inspect("container", name) if metadata is None else metadata
    trusted = mode in {"prepare", "publish"}
    key = "trusted_git" if trusted else "agent_runtime"
    expected_image = getattr(runtime.config, key + "_image_id")
    derived = engine.report["derived_images"].get(key) == expected_image
    entrypoint = (
        [
            "python3" if trusted else "python",
            "/opt/fixture/"
            + ("trusted_fixture.py" if trusted else "runtime_fixture.py"),
        ]
        if derived
        else [
            "python3" if trusted else "python",
            "-m",
            "agent_workflow.workers."
            + ("trusted_git.cli" if trusted else "agent_runtime.interfaces.cli"),
        ]
    )
    require(
        bool(re.fullmatch(r"[a-f0-9]{64}", data.get("Id", "")))
        and data.get("Name") == "/" + name
        and data.get("Config", {}).get("Labels", {}).get("my-wfc.phase") == "3.1"
        and data.get("Path") == entrypoint[0]
        and data.get("Args") == [*entrypoint[1:], mode],
        "worker identity or stage metadata differs",
    )
    require(data["Image"] == expected_image, "observed image mismatch")
    host = data["HostConfig"]
    require(
        data["Config"]["User"] == "10001:10001" and host["ReadonlyRootfs"],
        "container user/rootfs isolation",
    )
    require("ALL" in host["CapDrop"], "capabilities not dropped")
    require(
        any("no-new-privileges" in option for option in host["SecurityOpt"]),
        "privilege policy differs",
    )
    mounts = {
        item["Destination"]: item
        for item in data["Mounts"]
        if item["Type"] in {"bind", "volume"}
    }
    expected = {"/workspace"}
    if trusted:
        expected.add("/run/.secret/coder-app.pem")
        require(
            mounts.get("/run/.secret/coder-app.pem", {}).get("RW") is False
            and mounts["/run/.secret/coder-app.pem"]["Source"]
            == str(Path(runtime.config.pem).resolve()),
            "PEM source or read-only policy differs",
        )
    if mode == "code":
        expected.add("/home/coder/.codex")
        require(
            mounts.get("/home/coder/.codex", {}).get("Name") == engine.auth_volume,
            "unexpected OAuth volume",
        )
    require(set(mounts) == expected, "stage has unexpected mounts")
    require(mounts["/workspace"]["Source"] == str(stage), "workspace source changed")
    if mode in {"test", "probe"}:
        require(host["NetworkMode"] == "none", "test/probe network isolation differs")
    launch = next(item for item in reversed(engine.launches) if item["name"] == name)
    require(launch["id"] in (None, data["Id"]), "worker identity changed")
    require(launch["workspace"] == str(stage), "worker workspace ownership changed")
    if metadata is not None:
        return  # Recovery validation must not append/rewrite launch evidence.
    launch["id"] = data["Id"]
    record = {
        "stage": mode,
        "id": data["Id"],
        "started_at": data["State"]["StartedAt"],
        "observed_at": time.time(),
        "startup_error": data["State"]["Error"],
        "oom_killed": data["State"]["OOMKilled"],
        "limit_seconds": int(
            next(
                value.split("=", 1)[1]
                for value in data["Config"]["Env"]
                if value.startswith("WFC_RUNTIME_SECONDS=")
            )
        ),
        "image_id": data["Image"],
        "mount_destinations": sorted(mounts),
        "network": host["NetworkMode"],
        "isolation": "PASS",
        "exit_code": data["State"]["ExitCode"],
        "running": data["State"]["Running"],
    }
    engine.report.setdefault("stages", {}).setdefault(claim.dispatch_id, []).append(
        record
    )
    engine.save()


def guard_dispatch(
    engine: Engine, runtime, dispatch_id: str, *, launching: str | None = None
):
    """Check names only first; inspect only acknowledged run launches on recovery."""
    require(dispatch_id in engine.dispatches, "dispatch is not run-owned")
    names = engine.inventory("container")
    prefix = sandbox._dispatch_prefix(dispatch_id)
    require(
        not any(name == prefix or name.startswith(prefix + "-") for name in names),
        "unexpected custom sandbox; retain and stop",
    )
    for mode in ("prepare", "code", "test", "probe", "publish"):
        name = f"my-wfc-{dispatch_id}-{mode}"
        launches = [item for item in engine.launches if item["name"] == name]
        if launching == mode:
            require(not launches and name not in names, "dispatch name collision")
            continue
        require(
            not any(item["id"] is None for item in launches),
            "unsettled worker create; retain recovery evidence",
        )
        if name in names:
            require(len(launches) == 1, "foreign dispatch container; retain and stop")
            launch = launches[0]
            data = engine.inspect("container", name)
            require(data.get("Id") == launch["id"], "worker identity changed")
            # Reuse the exact image/mount/stage checks used on first observation.
            observe_stage(
                engine,
                runtime,
                SimpleNamespace(dispatch_id=dispatch_id),
                Path(launch["workspace"]),
                mode,
                metadata=data,
            )


def typed_worker_fixture(config):
    from agent_workflow.infrastructure.config.resolved_controller import (
        WorkerSettings,
        WorkerTaskSettings,
    )

    return WorkerSettings(
        **(
            config
            | {
                "tasks": {
                    task_id: WorkerTaskSettings(
                        worktree=task["worktree"],
                        write_paths=tuple(task["write_paths"]),
                        handoff_path=task["handoff_path"],
                    )
                    for task_id, task in config.get("tasks", {}).items()
                }
            }
        )
    )


def make_runtime(engine: Engine, config: dict, ledger, guard, state: Path):
    from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime
    from agent_workflow.infrastructure.runtime.sandbox import SandboxManager

    class ObservedRuntime(DockerRuntime):
        def stop(self, dispatch_id):
            with cleanup_budget():
                guard_dispatch(engine, self, dispatch_id)
                return super().stop(dispatch_id)

        def reconcile(self, dispatch_id):
            with cleanup_budget():
                guard_dispatch(engine, self, dispatch_id)
                return super().reconcile(dispatch_id)

        def bind_engine(self, dispatch_id):
            # Workspace preparation can fail after binding but before the first stage.
            # Journal the claim before even that pin can be written.
            if dispatch_id not in engine.dispatches:
                engine.dispatches.append(dispatch_id)
                engine.save()
            guard_dispatch(engine, self, dispatch_id)
            return super().bind_engine(dispatch_id)

        def run_stage(self, claim, stage, mode, prompt="", *, code_plan=None):
            if claim.dispatch_id not in engine.dispatches:
                engine.dispatches.append(claim.dispatch_id)
                engine.save()  # persist exact identities BEFORE any launch
            require(
                stage.resolve().is_relative_to(engine.scratch.resolve())
                and stage == stage.resolve(),
                "workspace is outside private run scope",
            )
            guard_dispatch(engine, self, claim.dispatch_id, launching=mode)
            if mode == "code":
                item = next(
                    item
                    for item in engine.resources
                    if item["kind"] == "volume" and item["name"] == engine.auth_volume
                )
                require(item["id"] is not None, "credential volume create unsettled")
                engine.owned(item, engine.inspect("volume", engine.auth_volume))
            launch = {
                "name": f"my-wfc-{claim.dispatch_id}-{mode}",
                "id": None,
                "workspace": str(stage),
            }
            engine.launches.append(launch)
            engine.report["active_stage"] = {
                "dispatch_id": claim.dispatch_id,
                "stage": mode,
            }
            engine.save()
            stage_error = None
            try:
                return super().run_stage(
                    claim, stage, mode, prompt, code_plan=code_plan
                )
            except BaseException as error:
                stage_error = error
                raise
            finally:
                # Observation is recovery evidence, not another execution phase.
                try:
                    with cleanup_budget():
                        observe_stage(engine, self, claim, stage, mode)
                except Exception as error:
                    launch["id"] = None
                    launch["observation_error"] = type(error).__name__
                    engine.save()
                    if stage_error is None:
                        raise
                    stage_error.add_note(
                        "Worker observation failed; reconciliation required"
                    )

    return ObservedRuntime(
        typed_worker_fixture(config),
        dispatch=ledger,
        leadership_guard=guard,
        sandbox=SandboxManager(state),
    )


def verify_timeout(
    marker: Path, token: str, observed: dict, error: Exception | None, elapsed: float
) -> float:
    from agent_workflow.application.exceptions import RuntimeExecutionError

    require(
        isinstance(error, (RuntimeExecutionError, TimeoutError)),
        "expected a runtime timeout failure",
    )
    require(
        marker.is_file() and marker.read_text() == token,
        "intended timeout workload did not start",
    )
    require(
        bool(observed.get("id"))
        and not observed.get("started_at", "0001").startswith("0001"),
        "worker did not launch",
    )
    require(
        not observed["startup_error"] and not observed["oom_killed"],
        "unrelated container failure",
    )
    require(
        observed["running"] or observed["exit_code"] == 124,
        "worker exited without timeout",
    )
    # Admission/startup delay must not masquerade as time spent executing.
    started_at = datetime.fromisoformat(
        observed["started_at"].replace("Z", "+00:00")
    ).timestamp()
    execution_age = observed["observed_at"] - started_at
    require(
        1 <= observed["limit_seconds"] <= 10
        and observed["limit_seconds"] - 0.5 <= execution_age <= elapsed + 0.5
        and elapsed < 25,
        "timeout did not reach its execution budget",
    )
    return execution_age


def production_stages(engine: Engine, config: dict):
    from agent_workflow.application.dispatch.ports import DispatchClaim
    from agent_workflow.domain.dispatch.identity import DispatchIdentity

    class StandaloneDispatch:
        def is_pre_launch(self, dispatch_id):
            return False

        def retire_pre_launch(self, dispatch_id):
            pass

    runtime = make_runtime(
        engine,
        config,
        StandaloneDispatch(),
        lambda: True,
        engine.scratch / "production-fences",
    )
    for mode in ("probe", "test", "timeout"):
        engine.report["active_check"] = "production-" + mode
        stage = engine.scratch / ("production-" + mode)
        stage.mkdir(mode=0o777)
        stage.chmod(0o777)
        token = uuid.uuid4().hex
        marker = stage / ".timeout-started"
        if mode != "probe":
            workload = (
                "def test_timeout():\n    from pathlib import Path\n    import time\n"
                f"    Path('.timeout-started').write_text('{token}')\n    time.sleep(60)\n"
            )
            (stage / "test_fixture.py").write_text(
                workload
                if mode == "timeout"
                else "def test_fixture():\n    assert 1 + 1 == 2\n"
            )
        claim = DispatchClaim(
            uuid.uuid4().hex,
            "PRODUCTION",
            "0" * 40,
            time.time() + (10 if mode == "timeout" else 60),
            0,
            identity=DispatchIdentity(1, 2, "fixture-app", 123),
        )
        started = time.monotonic()
        error, result, execution_age = None, b"", None
        try:
            try:
                result = runtime.run_stage(
                    claim, stage, "test" if mode == "timeout" else mode
                )
            except Exception as caught:
                error = caught
            if mode == "timeout":
                observations = engine.report.get("stages", {}).get(
                    claim.dispatch_id, []
                )
                execution_age = verify_timeout(
                    marker,
                    token,
                    observations[-1] if observations else {},
                    error,
                    time.monotonic() - started,
                )
            else:
                require(error is None, "production stage failed")
                require(
                    (
                        b"SANDBOX_WRITE_ALLOWED_OUTSIDE_DENIED"
                        if mode == "probe"
                        else b"1 passed"
                    )
                    in result,
                    "production stage receipt missing",
                )
        finally:
            stop_started = time.monotonic()
            runtime.stop(
                claim.dispatch_id
            )  # production stop verifies exact-name absence
            require(time.monotonic() - stop_started < 15, "runtime stop exceeded bound")
        runtime.release_engine(claim.dispatch_id)
        engine.report["checks"]["production-" + mode] = {
            "status": "PASS",
            "stop_seconds": time.monotonic() - stop_started,
            "workload_age_seconds": execution_age,
        }
        engine.save()


def refuse_replay(dispatch, task_id: str, observed: list) -> None:
    count = len(observed)  # snapshot BEFORE the call; observed is mutable
    require(
        dispatch.execute({task_id}, timeout=60) is False, "blocked dispatch replayed"
    )
    require(len(observed) == count, "fault replay launched a stage")


def run_cases(engine: Engine, config: dict, dsn: str, base: str):
    import unittest

    import pytest
    from pg_task_fixtures import authorize_task
    from sqlalchemy import text

    from agent_workflow.app_config import AppConfig
    from agent_workflow.application.dispatch.run_dispatch_pass import (
        RunDispatchPassUseCase,
    )
    from agent_workflow.application.exceptions import RuntimeExecutionError
    from agent_workflow.application.runtime.dtos import RuntimeSpec
    from agent_workflow.application.runtime.ports import RuntimeAdapters
    from agent_workflow.application.runtime.services.agent_execution import (
        AgentExecutionService,
    )
    from agent_workflow.application.task.use_cases.get_coder_assignment import (
        GetCoderAssignmentUseCase,
    )
    from agent_workflow.composition.review_deps import (
        create_get_review_context_use_case,
    )
    from agent_workflow.composition.task_handoff_deps import PostgresHandoffProvider
    from agent_workflow.domain.dispatch.identity import DispatchIdentity
    from agent_workflow.infrastructure.database.repositories.dispatch_ledger import (
        PostgresDispatchLedger,
    )
    from agent_workflow.infrastructure.database.session_factory import PostgresFactory
    from agent_workflow.infrastructure.postgres_leadership import (
        LeadershipDomain,
        PostgresLeadershipLock,
    )
    from agent_workflow.infrastructure.runtime.codex_plugin import CodexCLIPlugin
    from agent_workflow.infrastructure.runtime.registry import RuntimeRegistry
    from agent_workflow.infrastructure.runtime.worker_payload import (
        worker_assignment_payload,
    )
    from agent_workflow.infrastructure.runtime.workspace import RuntimeWorkspace

    check = unittest.TestCase()  # assertions remain active under Python -O
    identity = DispatchIdentity(1, 2, "fixture-app", 123)
    with PostgresFactory.open(AppConfig(pg_runtime_dsn=dsn)) as factory:
        ledger = PostgresDispatchLedger(
            factory, role="dev", phase="code", identity=identity
        )
        assignments = GetCoderAssignmentUseCase(
            create_get_review_context_use_case(factory)
        )
        for case in CASES:
            engine.report["active_check"] = case
            engine.save()
            task_id, branch = "E2E-" + case, "codex/E2E-" + case
            authorize_task(
                factory,
                dict(
                    task_id=task_id,
                    title="Disposable fixture",
                    description=case,
                    acceptance_criteria=["synthetic deterministic fixture"],
                    definition_of_done="fixture only",
                    repository="builacviet/agent-workflow",
                    branch=branch,
                    base_sha=base,
                    requested_effort="medium",
                    risk_level="LOW",
                    require_verified_effort=False,
                    context_paths=["handoff.md"],
                    synthetic=True,
                ),
            )
            worktree = engine.scratch / task_id
            worktree.mkdir()
            config["tasks"][task_id] = dict(
                worktree=str(worktree),
                write_paths=["answer.py", "handoff.md"],
                handoff_path="handoff.md",
            )
            leadership = PostgresLeadershipLock(factory, LeadershipDomain.CONTROLLER)
            runtime = make_runtime(
                engine,
                config,
                ledger,
                leadership.is_held,
                engine.scratch / "fixture-fences",
            )
            service = AgentExecutionService(
                adapter_factory=lambda guard: RuntimeAdapters(
                    runtime, RuntimeWorkspace(typed_worker_fixture(config))
                ),
                runtime_spec=lambda: RuntimeSpec("codex", "openai", "gpt-6.1-sol"),
                registry=RuntimeRegistry(
                    (CodexCLIPlugin(config["agent_runtime_image_id"]),)
                ),
                assignment_payload=worker_assignment_payload,
                dispatch=ledger,
                handoff_provider=PostgresHandoffProvider(factory),
                require_ci_tracking=False,
            )
            dispatch = RunDispatchPassUseCase(leadership, ledger, assignments, service)
            started = time.monotonic()
            timeout = 60 if case == "timeout" else 180
            engine.report["case_timeout_seconds"] = timeout
            engine.save()
            if case == "success":
                check.assertTrue(dispatch.execute({task_id}, timeout=timeout))
            else:
                with pytest.raises((RuntimeExecutionError, TimeoutError)):
                    dispatch.execute({task_id}, timeout=timeout)
            elapsed = time.monotonic() - started
            with factory.transaction() as connection:
                state = (
                    connection.execute(
                        text("""
                    SELECT d.dispatch_id, d.status, d.slot, d.result_sha,
                           t.status AS task_status, t.current_head_sha,
                           e.input_sha, e.published_head_sha, e.observed_image_id
                    FROM agent_dispatches d JOIN tasks t ON t.task_id=d.task_id
                    LEFT JOIN agent_execution_evidence e ON e.dispatch_id=d.dispatch_id
                    WHERE d.task_id=:task
                """),
                        {"task": task_id},
                    )
                    .mappings()
                    .one()
                )
            dispatch_id = state["dispatch_id"]
            observed = engine.report.get("stages", {}).get(dispatch_id, [])
            stages = [item["stage"] for item in observed]
            if case == "success":
                check.assertEqual(
                    (state["status"], state["slot"], state["task_status"]),
                    ("DONE", None, "READY_IN_REVIEW"),
                )
                check.assertEqual(stages, ["prepare", "code", "test", "publish"])
                check.assertEqual(
                    (state["input_sha"], state["observed_image_id"]),
                    (base, config["agent_runtime_image_id"]),
                )
                check.assertEqual(state["result_sha"], state["current_head_sha"])
                check.assertEqual(state["result_sha"], state["published_head_sha"])
                remote = worktree / ".runtime/dispatch" / dispatch_id / "remote.git"
                git = ["git", "-c", "safe.directory=" + str(remote), "-C", str(remote)]
                head = (
                    command([*git, "rev-parse", "refs/heads/" + branch])
                    .decode()
                    .strip()
                )
                check.assertEqual(head, state["result_sha"])
                handoff = command([*git, "show", head + ":handoff.md"]).decode()
                for required in (task_id, base, "exit 0"):
                    check.assertIn(required, handoff)
            else:
                check.assertEqual(
                    stages,
                    ["prepare", "code", "test"]
                    if case == "failed-test"
                    else ["prepare", "code"],
                )
                check.assertEqual(observed[0]["exit_code"], 0)
                check.assertEqual(
                    (state["status"], state["slot"], state["result_sha"]),
                    ("BLOCKED", 1, None),
                )
                check.assertIsNone(state["current_head_sha"])
                check.assertIsNone(state["input_sha"])
                if case == "timeout":
                    require(
                        50 <= elapsed < 100 and observed[-1]["running"],
                        "Code workload did not time out",
                    )
                else:
                    check.assertNotEqual(observed[-1]["exit_code"], 0)
                    check.assertFalse(observed[-1]["running"])
                check.assertTrue(runtime.sandbox._engine_path(dispatch_id).exists())
                replacement = PostgresLeadershipLock(
                    factory, LeadershipDomain.CONTROLLER
                )
                refuse_replay(
                    RunDispatchPassUseCase(replacement, ledger, assignments, service),
                    task_id,
                    observed,
                )
                recovery_lock = PostgresLeadershipLock(
                    factory, LeadershipDomain.CONTROLLER
                )
                check.assertTrue(recovery_lock.try_acquire())
                recovery = make_runtime(
                    engine,
                    config,
                    ledger,
                    recovery_lock.is_held,
                    engine.scratch / "fixture-fences",
                )
                try:
                    recovery.reconcile(dispatch_id)
                    ledger.acknowledge(dispatch_id)
                    recovery.release_engine(dispatch_id)
                finally:
                    recovery_lock.release()
                with factory.transaction() as connection:
                    recovered = connection.execute(
                        text(
                            "SELECT status, slot FROM agent_dispatches WHERE dispatch_id=:dispatch"
                        ),
                        {"dispatch": dispatch_id},
                    ).one()
                check.assertEqual(tuple(recovered), ("ACKNOWLEDGED", None))
            check.assertFalse(runtime.sandbox._engine_path(dispatch_id).exists())
            engine.report["checks"][case] = dict(
                status="PASS",
                state=dict(state),
                elapsed_seconds=elapsed,
                reconciled=case != "success",
            )
            engine.save()


def main() -> int:
    scratch, source_sha, postgres_image = sys.argv[1:]
    scratch = Path(scratch)
    require(
        SOURCE == scratch / "source"
        and scratch.parent == Path("/var/tmp")
        and scratch.stat().st_mode & 0o077 == 0,
        "invoke the private archived runner",
    )
    authorization = json.loads((scratch / "report.json").read_text())
    require(
        authorization
        == {"source_sha": source_sha, "status": "NOT VERIFIED", "owner_local": True},
        "missing runner authorization",
    )
    engine = Engine(scratch, None, source_sha=source_sha)

    def expired(signum, frame):
        raise TimeoutError("Owner execution budget exceeded")

    previous_alarm_handler = signal.signal(signal.SIGALRM, expired)
    signal.alarm(3600)
    failed = False
    try:
        engine.report["active_check"] = "host-dependencies"
        for module in ("pydantic", "sqlalchemy", "psycopg", "alembic"):
            importlib.import_module(module)
        engine.report["checks"]["host-dependencies"] = "PASS"
        engine.report["active_check"] = "preflight"
        engine.preflight()
        engine.report["active_check"] = "production-images"
        trusted, runtime = production_images(engine)
        engine.report["checks"]["production-images"] = "PASS"
        engine.report["active_check"] = "production-runtime-config"
        pem = engine.scratch / "synthetic.pem"
        with pem.open("x") as handle:
            handle.write("SYNTHETIC FIXTURE ONLY - NOT A PRIVATE KEY\n")
        pem.chmod(0o444)
        production_stages(engine, runtime_config(engine, trusted, runtime, pem=pem))
        engine.report["active_check"] = "derived-images"
        fixture_context = engine.scratch / "fixture-build"
        fixture_context.mkdir()
        shutil.copytree(
            Path(__file__).parent,
            fixture_context,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        seed = engine.scratch / "seed"
        base = seed_repository(seed)
        command(
            [
                "git",
                "-C",
                str(seed),
                "bundle",
                "create",
                str(fixture_context / "seed.bundle"),
                "HEAD",
            ]
        )
        trusted_fixture, runtime_fixture = [
            engine.build(
                fixture_context / (worker + ".Dockerfile"),
                fixture_context,
                worker + "-fixture",
                parent=parent,
            )
            for worker, parent in (("trusted", trusted), ("runtime", runtime))
        ]
        engine.report["derived_images"] = dict(
            trusted_git=trusted_fixture, agent_runtime=runtime_fixture
        )
        engine.report["checks"]["derived-images"] = "PASS"
        engine.report["active_check"] = "synthetic-volume"
        engine.volume()
        engine.report["active_check"] = "postgres"
        dsn = postgres(engine, postgres_image)
        engine.report["checks"]["postgres"] = "PASS"
        engine.report["active_check"] = "two_worker_fixture"
        engine.report.pop("active_stage", None)
        engine.save()
        run_cases(
            engine,
            runtime_config(engine, trusted_fixture, runtime_fixture, pem=pem),
            dsn,
            base,
        )
        engine.report["checks"]["two_worker_fixture"] = "PASS"
    except BaseException as error:
        failed = True
        engine.report["failure_type"] = type(error).__name__
        if isinstance(error, FixtureCommandError):
            engine.report["command_failure"] = error.diagnostic
        engine.report["checks"][engine.report.get("active_check", "unknown")] = "FAIL"
        engine.report["recovery"] = (
            "Do not rerun publication. Inspect this run's journal and fences on the recorded trusted daemon. Never prune or touch foreign resources."
        )
    finally:
        signal.alarm(0)  # cleanup has separately bounded commands
        signal.signal(signal.SIGALRM, previous_alarm_handler)
        # Never delete a legacy volume that we did not create and independently own.
        cleaned = engine.cleanup()
        engine.report["status"] = "FAIL" if failed or not cleaned else "PASS"
        engine.save()
    return int(failed or not cleaned)


if __name__ == "__main__":
    raise SystemExit(main())
