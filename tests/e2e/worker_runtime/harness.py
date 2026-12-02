"""Owner-only fixture harness. No Docker operations occur at import time.

Production adapters are invoked unchanged; subclasses observe launch evidence only.
All external service ports in the derived images are explicitly synthetic.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[3]
AUTH_VOLUME = "techlead-review-poc_codex_auth"
LABEL = "org.agent-workflow.e2e.run"
CASES = (
    "success",
    "failed-code",
    "failed-test",
    "timeout",
    "stale-result",
    "mismatched-result",
)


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
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("bounded fixture command failed; output withheld") from None


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise AssertionError(reason)


class Engine:
    def __init__(self, scratch: Path, daemon_id: str, *, source_sha: str | None = None):
        self.scratch, self.daemon_id = scratch, daemon_id
        self.host = os.environ.get("DOCKER_HOST", "")
        self.run_id = uuid.uuid4().hex
        self.resources: list[dict] = []
        self.dispatches: list[str] = []
        self.report: dict = {
            "status": "NOT VERIFIED",
            "source_sha": source_sha,
            "owner_local": True,
            "daemon_id": daemon_id,
            "run_id": self.run_id,
            "production_images": {},
            "derived_images": {},
            "checks": {
                name: "NOT VERIFIED"
                for name in (
                    "preflight",
                    "production-images",
                    "production-probe",
                    "production-test",
                    "production-timeout",
                    "derived-images",
                    "postgres",
                    *CASES,
                    "two_worker_fixture",
                )
            },
            "live_github": "NOT VERIFIED",
            "live_model": "NOT VERIFIED",
            "fixture_network": "Test-only entrypoints deny socket creation with additional seccomp; production networking is unchanged",
            "cleanup": "NOT VERIFIED",
        }
        self.save()

    def save(self):
        # Atomic journals survive a process interruption; no command output or DSN.
        for name, data in (
            (
                "journal",
                {
                    "daemon_id": self.daemon_id,
                    "docker_host": self.host,
                    "run_id": self.run_id,
                    "source_sha": self.report["source_sha"],
                    "resources": self.resources,
                    "dispatches": self.dispatches,
                },
            ),
            ("report", self.report),
        ):
            target = self.scratch / (name + ".json")
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, indent=2) + "\n")
            temporary.replace(target)

    def docker(self, *args: str, timeout=30) -> bytes:
        # Pin endpoint through sanitized DOCKER_HOST; reject daemon changes before effects.
        actual = (
            command(
                ["docker", "--host", self.host, "info", "--format", "{{.ID}}"],
                timeout=10,
            )
            .decode()
            .strip()
        )
        require(actual == self.daemon_id, "daemon identity changed; retain journal")
        return command(["docker", "--host", self.host, *args], timeout=timeout)

    def preflight(self):
        from agent_workflow.infrastructure.runtime.sandbox import _require_engine

        require(
            _require_engine() == self.daemon_id, "production engine admission failed"
        )
        # Nothing from another run, including stopped containers/anonymous volumes.
        require(
            not self.docker("container", "ls", "-aq").strip(),
            "engine is not empty: containers",
        )
        volumes = self.docker("volume", "ls", "-q").decode().splitlines()
        require(
            AUTH_VOLUME not in volumes,
            "legacy OAuth volume exists; never inspect/read/delete it",
        )
        require(not volumes, "engine is not empty: volumes")
        networks = [
            json.loads(line)
            for line in self.docker("network", "ls", "--format", "{{json .}}")
            .decode()
            .splitlines()
        ]
        require(
            all(row["Name"] in {"bridge", "host", "none"} for row in networks),
            "engine has foreign networks",
        )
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
        labels = (
            metadata.get("Labels")
            if item["kind"] in {"volume", "network"}
            else metadata["Config"].get("Labels")
        )
        require(
            (labels or {}).get(LABEL) == self.run_id,
            "foreign resource; retain and stop",
        )
        actual = metadata.get("Id", metadata.get("Name"))
        require(item["id"] is None or actual == item["id"], "resource identity changed")
        return actual

    def volume(self):
        # Recheck immediately before create; never use Docker's implicit volume creation.
        require(
            AUTH_VOLUME not in self.docker("volume", "ls", "-q").decode().splitlines(),
            "OAuth volume appeared",
        )
        item = self.intent("volume", AUTH_VOLUME)
        self.docker(
            "volume", "create", "--label", f"{LABEL}={self.run_id}", AUTH_VOLUME
        )
        item["id"] = self.owned(item, self.inspect("volume", AUTH_VOLUME))
        self.save()

    def build(
        self, recipe: Path, context: Path, key: str, *, parent: str | None = None
    ) -> str:
        tag = f"wfc-e2e-{self.run_id}:{key}"
        item = self.intent("image", tag)
        args = [
            "build",
            "--label",
            f"{LABEL}={self.run_id}",
            "-t",
            tag,
            "-f",
            str(recipe),
        ]
        if parent:
            args += ["--build-arg", "PRODUCTION_IMAGE=" + parent]
        self.docker(*args, str(context), timeout=900)
        metadata = self.inspect("image", tag)
        item["id"] = self.owned(item, metadata)
        require(
            bool(re.fullmatch(r"sha256:[a-f0-9]{64}", item["id"])),
            "invalid built image ID",
        )
        self.save()
        return item["id"]

    def run(
        self,
        image: str,
        key: str,
        args: list[str],
        *,
        options: list[str] = (),
        timeout=30,
    ) -> bytes:
        name = f"wfc-e2e-{self.run_id}-{key}"
        item = self.intent("container", name)
        try:
            return self.docker(
                "run",
                "--name",
                name,
                "--label",
                f"{LABEL}={self.run_id}",
                "--pull=never",
                *options,
                image,
                *args,
                timeout=timeout,
            )
        finally:
            # Failed creates are retained as intents; no guessed cleanup.
            if (
                name
                in self.docker("container", "ls", "-a", "--format", "{{.Names}}")
                .decode()
                .splitlines()
            ):
                item["id"] = self.owned(item, self.inspect("container", name))
                self.save()

    def inventory(self, kind: str) -> list[str]:
        argv = {
            "container": ("container", "ls", "-a", "--format", "{{.Names}}"),
            "volume": ("volume", "ls", "--format", "{{.Name}}"),
            "network": ("network", "ls", "--format", "{{.Name}}"),
            "image": ("image", "ls", "--format", "{{.Repository}}:{{.Tag}}"),
        }[kind]
        return self.docker(*argv).decode().splitlines()

    def cleanup(self):
        failures = []
        for item in reversed(self.resources):
            if item["cleaned"]:
                continue
            try:
                kind, name = item["kind"], item["name"]
                if name not in self.inventory(kind):
                    item["cleaned"] = True
                    self.save()
                    continue
                self.owned(item, self.inspect(kind, name))
                operation = (
                    [kind, "rm", name]
                    if kind != "container"
                    else ["container", "rm", "-f", name]
                )
                self.docker(*operation)
                require(
                    name not in self.inventory(kind), "resource cleanup unconfirmed"
                )
                item["cleaned"] = True
                self.save()
            except Exception:
                failures.append(item["name"])
        try:
            existing = (
                self.docker("container", "ls", "-a", "--format", "{{.Names}}")
                .decode()
                .splitlines()
            )
            for dispatch_id in self.dispatches:
                for stage in ("prepare", "code", "test", "publish", "probe"):
                    exact_name = f"my-wfc-{dispatch_id}-{stage}"
                    if exact_name in existing:
                        failures.append(exact_name)
        except Exception:
            failures.append("runtime-container-inventory-unconfirmed")
        pins = [
            str(path.relative_to(self.scratch))
            for name in ("production-fences", "fixture-fences")
            for dispatch_id in self.dispatches
            if (path := self.scratch / name / (dispatch_id + ".engine")).exists()
        ]
        self.report["retained_engine_pins"] = pins
        self.report["terminal_state"] = "NOT VERIFIED" if failures or pins else "PASS"
        self.report["cleanup"] = "FAIL" if failures else "PASS"
        self.report["retained_resource_names"] = failures
        self.save()
        return not failures and not pins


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
        metadata = engine.inspect("image", image)
        from agent_workflow.infrastructure.runtime.sandbox import _local_image

        require(
            _local_image(image, builtin_worker=True) == image,
            "production image admission differs",
        )
        config = metadata["Config"]
        require(
            config["Entrypoint"] == [interpreter, "-m", module],
            "fixed production entrypoint differs",
        )
        require(
            config["User"] == "10001:10001" and config["WorkingDir"] == "/workspace",
            "production user/workdir differs",
        )
        # Execute every packaged import using the production image, not a fixture image.
        script = (
            "import pathlib,importlib; root=pathlib.Path('/opt/worker-src'); "
            "files=list(root.rglob('*.py')); assert files; "
            f"assert not any('{other}' in str(p) or '/database/' in str(p) or '/controller' in str(p) for p in files); "
            "assert not pathlib.Path('/opt/fixture').exists(); "
            "[importlib.import_module('.'.join((p.relative_to(root).with_suffix('').parts[:-1] "
            "if p.name=='__init__.py' else p.relative_to(root).with_suffix('').parts))) for p in files]"
        )
        engine.run(
            image,
            key + "-imports",
            ["-c", script],
            options=[
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges:true",
                "--entrypoint",
                interpreter,
            ],
        )
        if key == "agent-runtime":
            version = engine.run(
                image,
                "codex-version",
                ["--version"],
                options=["--network=none", "--read-only", "--entrypoint", "codex"],
            )
            require(
                version.strip() == b"codex-cli 0.161.0",
                "installed Codex version differs",
            )
        else:
            engine.run(
                image,
                "trusted-tooling",
                [
                    "-c",
                    "import shutil; assert not any(shutil.which(p) for p in ('node','npm','codex','pytest'))",
                ],
                options=["--network=none", "--read-only", "--entrypoint", interpreter],
            )
        try:
            engine.run(
                image,
                key + "-invalid-stage",
                ["invalid-stage"],
                options=["--network=none", "--read-only"],
            )
        except RuntimeError:
            rejected = engine.inspect(
                "container", f"wfc-e2e-{engine.run_id}-{key}-invalid-stage"
            )
            require(
                rejected["State"]["ExitCode"] != 0 and not rejected["State"]["Error"],
                "production invalid stage did not execute/fail closed",
            )
        else:
            raise AssertionError("production entrypoint accepted invalid stage")
        engine.report["production_images"][key] = {
            "id": image,
            "entrypoint_contents": "PASS",
        }
        pins.append(image)
        engine.save()
    require(pins[0] != pins[1], "worker image IDs must be distinct")
    return tuple(pins)


def postgres(engine: Engine, reference: str) -> str:
    engine.docker("pull", reference, timeout=300)
    image = engine.inspect("image", reference)["Id"]
    engine.report["postgres_image_id"] = image
    password = uuid.uuid4().hex  # disposable fixture only; never written to reports
    name = f"wfc-e2e-{engine.run_id}-postgres"
    network_name = f"wfc-e2e-{engine.run_id}-pg"
    network = engine.intent("network", network_name)
    engine.docker(
        "network",
        "create",
        "--internal",
        "--label",
        f"{LABEL}={engine.run_id}",
        network_name,
    )
    metadata = engine.inspect("network", network_name)
    network["id"] = engine.owned(network, metadata)
    require(metadata["Internal"] is True, "PG network is not internal")
    engine.save()
    engine.run(
        image,
        "postgres",
        [],
        options=[
            "-d",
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
        timeout=30,
    )
    metadata = engine.inspect("container", name)
    bindings = metadata["NetworkSettings"]["Ports"]["5432/tcp"]
    require(
        len(bindings) == 1 and bindings[0]["HostIp"] == "127.0.0.1",
        "PG port is not private loopback",
    )
    dsn = f"postgresql+psycopg://fixture:{password}@127.0.0.1:{int(bindings[0]['HostPort'])}/workflow_test"
    from sqlalchemy import create_engine, text

    database = create_engine(
        dsn, connect_args={"connect_timeout": 2}, hide_parameters=True
    )
    try:
        for attempt in range(30):
            try:
                with database.connect() as connection:
                    require(
                        connection.execute(text("SELECT 1")).scalar_one() == 1,
                        "PG readiness",
                    )
                    version = int(
                        connection.execute(text("SHOW server_version_num")).scalar_one()
                    )
                    require(
                        160000 <= version < 170000, "fixture requires PostgreSQL 16"
                    )
                break
            except Exception:
                if attempt == 29:
                    raise RuntimeError(
                        "disposable PostgreSQL readiness timed out"
                    ) from None
                time.sleep(1)
    finally:
        database.dispose()
    env = dict(os.environ, PG_MIGRATOR_DSN=dsn)
    command(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=SOURCE,
        env=env,
        timeout=60,
    )
    return dsn


def runtime_config(engine: Engine, trusted: str, runtime: str) -> dict:
    pem = engine.scratch / "synthetic.pem"
    pem.write_text("SYNTHETIC FIXTURE ONLY - NOT A PRIVATE KEY\n")
    pem.chmod(0o444)
    profile = SOURCE / "docker/coder-seccomp.json"
    return {
        "trusted_git_image_id": trusted,
        "agent_runtime_image_id": runtime,
        "app_id": 1,
        "installation_id": 2,
        "app_slug": "fixture-app",
        "bot_id": 123,
        "pem": str(pem),
        "codex_auth_volume": AUTH_VOLUME,
        "runtime": "codex",
        "model": "gpt-6.1-sol",
        "seccomp_profile": str(profile),
        "seccomp_sha256": hashlib.sha256(profile.read_bytes()).hexdigest(),
        "tasks": {},
    }


def observe_stage(engine: Engine, runtime, claim, stage: Path, mode: str):
    name = f"my-wfc-{claim.dispatch_id}-{mode}"
    names = (
        engine.docker("container", "ls", "-a", "--format", "{{.Names}}")
        .decode()
        .splitlines()
    )
    if name not in names:
        return
    data = engine.inspect("container", name)
    trusted = mode in {"prepare", "publish"}
    expected_image = runtime.config[
        "trusted_git_image_id" if trusted else "agent_runtime_image_id"
    ]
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
            == str(Path(runtime.config["pem"]).resolve()),
            "PEM source or read-only policy differs",
        )
    if mode == "code":
        expected.add("/home/coder/.codex")
        require(
            mounts.get("/home/coder/.codex", {}).get("Name") == AUTH_VOLUME,
            "unexpected OAuth volume",
        )
    require(set(mounts) == expected, "stage has unexpected mounts")
    require(mounts["/workspace"]["Source"] == str(stage), "workspace source changed")
    if mode in {"test", "probe"}:
        require(host["NetworkMode"] == "none", "test/probe network isolation differs")
    record = {
        "stage": mode,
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


def make_runtime(engine: Engine, config: dict, ledger, guard, state: Path):
    from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime
    from agent_workflow.infrastructure.runtime.sandbox import SandboxManager

    class ObservedRuntime(DockerRuntime):
        def bind_engine(self, dispatch_id):
            # Workspace preparation can fail after binding but before the first stage.
            # Journal the claim before even that pin can be written.
            if dispatch_id not in engine.dispatches:
                engine.dispatches.append(dispatch_id)
                engine.save()
            return super().bind_engine(dispatch_id)

        def run_stage(self, claim, stage, mode, prompt="", *, code_plan=None):
            if claim.dispatch_id not in engine.dispatches:
                engine.dispatches.append(claim.dispatch_id)
                engine.save()  # persist exact identities BEFORE any launch
            engine.report["active_stage"] = {
                "dispatch_id": claim.dispatch_id,
                "stage": mode,
            }
            engine.save()
            try:
                return super().run_stage(
                    claim, stage, mode, prompt, code_plan=code_plan
                )
            finally:
                observe_stage(engine, self, claim, stage, mode)

    return ObservedRuntime(
        config, dispatch=ledger, leadership_guard=guard, sandbox=SandboxManager(state)
    )


def production_stages(engine: Engine, config: dict):
    from agent_workflow.application.dispatch.ports import DispatchClaim
    from agent_workflow.application.exceptions import RuntimeExecutionError
    from agent_workflow.domain.dispatch.identity import DispatchIdentity
    from agent_workflow.domain.exceptions import BusinessRuleError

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
        engine.save()
        stage = engine.scratch / ("production-" + mode)
        stage.mkdir(mode=0o777)
        stage.chmod(0o777)
        if mode != "probe":
            (stage / "test_fixture.py").write_text(
                "def test_fixture():\n    assert 1 + 1 == 2\n"
                if mode == "test"
                else "def test_timeout():\n    import time\n    time.sleep(30)\n"
            )
        claim = DispatchClaim(
            uuid.uuid4().hex,
            "PRODUCTION",
            "0" * 40,
            time.time() + (3 if mode == "timeout" else 60),
            0,
            identity=DispatchIdentity(1, 2, "fixture-app", 123),
        )
        try:
            if mode == "timeout":
                started = time.monotonic()
                try:
                    runtime.run_stage(claim, stage, "test")
                except (TimeoutError, BusinessRuleError, RuntimeExecutionError):
                    require(time.monotonic() - started < 25, "timeout was not bounded")
                else:
                    raise AssertionError("timeout stage completed unexpectedly")
            else:
                result = runtime.run_stage(claim, stage, mode)
                if mode == "probe":
                    require(
                        b"SANDBOX_WRITE_ALLOWED_OUTSIDE_DENIED" in result,
                        "production probe receipt missing",
                    )
                else:
                    require(b"1 passed" in result, "production test did not run")
        finally:
            runtime.stop(claim.dispatch_id)
        runtime.release_engine(claim.dispatch_id)
        engine.report["checks"]["production-" + mode] = "PASS"
        engine.save()


def run_cases(engine: Engine, config: dict, dsn: str, base: str):
    from sqlalchemy import text

    from agent_workflow.app_config import AppConfig
    from agent_workflow.application.dispatch.run_dispatch_pass import (
        RunDispatchPassUseCase,
    )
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
    from agent_workflow.composition.task_deps import create_authorize_task_use_case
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
    from agent_workflow.interfaces.cli.task_spec import ProvisionTaskSpec

    identity = DispatchIdentity(1, 2, "fixture-app", 123)
    with PostgresFactory.open(AppConfig(pg_runtime_dsn=dsn)) as factory:
        ledger = PostgresDispatchLedger(
            factory, role="dev", phase="code", identity=identity
        )
        for case in CASES:
            engine.report["active_check"] = case
            engine.save()
            task_id = "E2E-" + case
            branch = "codex/" + task_id
            spec = ProvisionTaskSpec(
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
            )
            with create_authorize_task_use_case(factory) as authorize:
                authorize.execute(spec.to_command())
            worktree = engine.scratch / task_id
            worktree.mkdir()
            config["tasks"][task_id] = {
                "worktree": str(worktree),
                "write_paths": ["answer.py", "handoff.md"],
                "handoff_path": "handoff.md",
            }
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
                    runtime, RuntimeWorkspace(config)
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
            dispatch = RunDispatchPassUseCase(
                leadership,
                ledger,
                GetCoderAssignmentUseCase(create_get_review_context_use_case(factory)),
                service,
            )
            caught = None
            started = time.monotonic()
            try:
                require(
                    dispatch.execute({task_id}, timeout=60),
                    "Controller did not claim fixture",
                )
            except Exception as error:
                caught = type(
                    error
                ).__name__  # never record potentially secret exception content
            with factory.transaction() as connection:
                row = (
                    connection.execute(
                        text(
                            "SELECT dispatch_id, status, slot, result_sha FROM agent_dispatches WHERE task_id=:task"
                        ),
                        {"task": task_id},
                    )
                    .mappings()
                    .one()
                )
                task = (
                    connection.execute(
                        text(
                            "SELECT status, current_head_sha FROM tasks WHERE task_id=:task"
                        ),
                        {"task": task_id},
                    )
                    .mappings()
                    .one()
                )
                evidence = (
                    connection.execute(
                        text(
                            "SELECT input_sha, published_head_sha, observed_image_id FROM agent_execution_evidence WHERE dispatch_id=:dispatch"
                        ),
                        {"dispatch": row["dispatch_id"]},
                    )
                    .mappings()
                    .all()
                )
            elapsed = time.monotonic() - started
            dispatch_id = row["dispatch_id"]
            stage = worktree / ".runtime/dispatch" / dispatch_id
            observed = engine.report.get("stages", {}).get(dispatch_id, [])
            if case == "success":
                require(caught is None, "success flow raised")
                require(
                    row["status"] == "DONE" and row["slot"] is None,
                    "dispatch not terminal",
                )
                require(
                    task["status"] == "READY_IN_REVIEW"
                    and task["current_head_sha"] == row["result_sha"],
                    "handoff state mismatch",
                )
                require(
                    len(evidence) == 1
                    and evidence[0]["input_sha"] == base
                    and evidence[0]["published_head_sha"] == row["result_sha"]
                    and evidence[0]["observed_image_id"]
                    == config["agent_runtime_image_id"],
                    "PG runtime evidence mismatch",
                )
                require(
                    [item["stage"] for item in observed]
                    == ["prepare", "code", "test", "publish"],
                    "success stage sequence differs",
                )
                head = (
                    command(
                        [
                            "git",
                            "-c",
                            "safe.directory=" + str(stage / "remote.git"),
                            "-C",
                            str(stage / "remote.git"),
                            "rev-parse",
                            "refs/heads/" + branch,
                        ]
                    )
                    .decode()
                    .strip()
                )
                require(head == row["result_sha"], "disposable remote/head mismatch")
                handoff = command(
                    [
                        "git",
                        "-c",
                        "safe.directory=" + str(stage / "remote.git"),
                        "-C",
                        str(stage / "remote.git"),
                        "show",
                        head + ":handoff.md",
                    ]
                ).decode()
                require(
                    task_id in handoff and base in handoff and "exit 0" in handoff,
                    "handoff contents differ",
                )
                require(
                    not runtime.sandbox._engine_path(dispatch_id).exists(),
                    "terminal engine pin retained",
                )
            else:
                require(caught is not None, "fault flow unexpectedly succeeded")
                expected_stages = (
                    ["prepare", "code", "test"]
                    if case == "failed-test"
                    else ["prepare", "code"]
                )
                require(
                    [item["stage"] for item in observed] == expected_stages,
                    "fault occurred at the wrong stage",
                )
                require(observed[0]["exit_code"] == 0, "fixture preparation failed")
                if case == "timeout":
                    require(
                        50 <= elapsed < 100,
                        "code timeout was not observed within its bound",
                    )
                else:
                    require(
                        observed[-1]["exit_code"] != 0 and not observed[-1]["running"],
                        "expected worker failure not observed",
                    )
                require(
                    row["status"] == "BLOCKED"
                    and row["slot"] == 1
                    and row["result_sha"] is None,
                    "fault dispatch not blocked",
                )
                require(
                    task["current_head_sha"] is None and not evidence,
                    "fault produced handoff/evidence",
                )
                require(
                    not any(item["stage"] == "publish" for item in observed),
                    "fault reached publication",
                )
                require(
                    runtime.sandbox._engine_path(dispatch_id).exists(),
                    "recovery pin missing",
                )
                # A second Controller pass must not replay the blocked slot.
                replacement_lock = PostgresLeadershipLock(
                    factory, LeadershipDomain.CONTROLLER
                )
                require(
                    not RunDispatchPassUseCase(
                        replacement_lock, ledger, dispatch._assignment, service
                    ).execute({task_id}, timeout=60),
                    "blocked dispatch replayed",
                )
                require(
                    len(engine.report["stages"][dispatch_id]) == len(observed),
                    "fault replay launched a stage",
                )
                # Explicit local reconciliation, no retry of uncertain publication.
                recovery_lock = PostgresLeadershipLock(
                    factory, LeadershipDomain.CONTROLLER
                )
                require(recovery_lock.try_acquire(), "recovery leadership unavailable")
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
                require(
                    not recovery.sandbox._engine_path(dispatch_id).exists(),
                    "reconciled pin remains",
                )
                with factory.transaction() as connection:
                    recovered = connection.execute(
                        text(
                            "SELECT status, slot FROM agent_dispatches WHERE dispatch_id=:dispatch"
                        ),
                        {"dispatch": dispatch_id},
                    ).one()
                require(
                    tuple(recovered) == ("ACKNOWLEDGED", None),
                    "recovery ledger not terminal",
                )
            engine.report["checks"][case] = {
                "status": "PASS",
                "dispatch_id": dispatch_id,
                "expected_failure": case != "success",
                "error_type": caught,
                "elapsed_seconds": round(elapsed, 2),
                "initial_dispatch_status": row["status"],
                "task_status": task["status"],
                "published_head_sha": row["result_sha"],
                "runtime_evidence_count": len(evidence),
                "recovery": "terminal pin absent"
                if case == "success"
                else "BLOCKED pin retained, replay refused, reconciled and ACKNOWLEDGED",
            }
            engine.save()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", required=True, type=Path)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--postgres-image", required=True)
    args = parser.parse_args()
    host = os.environ.get("DOCKER_HOST", "")
    if (
        not re.fullmatch(r"unix:///[A-Za-z0-9_./-]+", host)
        or host in {"unix:///var/run/docker.sock", "unix:///run/docker.sock"}
        or os.environ.get("DOCKER_CONTEXT")
        or args.scratch.resolve() != args.scratch
        or SOURCE != args.scratch / "source"
        or args.scratch.parent != Path("/var/tmp")
        or not args.scratch.name.startswith("wfc-e2e-")
        or args.scratch.stat().st_mode & 0o077
        or not re.fullmatch(r"[a-f0-9]{40}", args.source_sha)
        or not re.fullmatch(r"postgres@sha256:[a-f0-9]{64}", args.postgres_image)
    ):
        parser.error(
            "invoke the reviewed Owner runner; unsafe internal harness arguments"
        )
    authorization = json.loads((args.scratch / "report.json").read_text())
    if (
        authorization.get("owner_local") is not True
        or authorization.get("source_sha") != args.source_sha
    ):
        parser.error("missing runner authorization artifact")
    engine = Engine(args.scratch, args.daemon_id, source_sha=args.source_sha)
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
        production_stages(engine, runtime_config(engine, trusted, runtime))
        engine.report["active_check"] = "derived-images"
        fixture_context = engine.scratch / "fixture-build"
        fixture_context.mkdir()
        for name in (
            "runtime_fixture.py",
            "deny_network.py",
            "trusted_fixture.py",
            "runtime.Dockerfile",
            "trusted.Dockerfile",
        ):
            shutil.copyfile(Path(__file__).parent / name, fixture_context / name)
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
        trusted_fixture = engine.build(
            fixture_context / "trusted.Dockerfile",
            fixture_context,
            "trusted-fixture",
            parent=trusted,
        )
        runtime_fixture = engine.build(
            fixture_context / "runtime.Dockerfile",
            fixture_context,
            "runtime-fixture",
            parent=runtime,
        )
        engine.report["derived_images"] = {
            "trusted_git": trusted_fixture,
            "agent_runtime": runtime_fixture,
        }
        engine.report["checks"]["derived-images"] = "PASS"
        engine.volume()
        engine.report["active_check"] = "postgres"
        dsn = postgres(engine, args.postgres_image)
        engine.report["checks"]["postgres"] = "PASS"
        run_cases(
            engine, runtime_config(engine, trusted_fixture, runtime_fixture), dsn, base
        )
        engine.report["checks"]["two_worker_fixture"] = "PASS"
    except BaseException as error:
        failed = True
        engine.report["failure_type"] = type(error).__name__
        engine.report["checks"][engine.report.get("active_check", "unknown")] = "FAIL"
        engine.report["recovery"] = (
            "Do not rerun publication. Inspect this run's journal and fences on the recorded isolated daemon. Never prune or touch foreign resources."
        )
    finally:
        # Never delete a legacy volume that we did not create and independently own.
        cleaned = engine.cleanup()
        engine.report["status"] = "FAIL" if failed or not cleaned else "PASS"
        engine.save()
    return int(failed or not cleaned)


if __name__ == "__main__":
    raise SystemExit(main())
