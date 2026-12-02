"""Recover only a timed-out successful synthetic publication, never replay it."""

from __future__ import annotations

import json
import os
import re
import signal
import stat
import sys
from pathlib import Path

from harness import (
    Engine,
    command,
    make_runtime,
    require,
    runtime_config,
)

from agent_workflow.app_config import AppConfig
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.infrastructure.database.repositories.dispatch_ledger import (
    PostgresDispatchLedger,
)
from agent_workflow.infrastructure.database.session_factory import PostgresFactory
from agent_workflow.infrastructure.postgres_leadership import (
    LeadershipDomain,
    PostgresLeadershipLock,
)


def private_file(path: Path, root: Path) -> Path:
    require(
        path.resolve(strict=True) == path and path.is_relative_to(root),
        "unsafe evidence path",
    )
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafe evidence file")
    return path


def restore(scratch: Path, expected_source: str) -> tuple[Engine, str]:
    require(
        scratch.parent == Path("/var/tmp")
        and scratch.name.startswith("wfc-e2e-")
        and scratch.resolve(strict=True) == scratch
        and scratch.is_dir()
        and scratch.stat().st_uid == os.getuid()
        and scratch.stat().st_mode & 0o077 == 0,
        "private Owner run required",
    )
    report = json.loads(private_file(scratch / "report.json", scratch).read_text())
    run_id = report["run_id"]
    require(
        report.get("owner_local") is True
        and report.get("source_sha") == expected_source
        and report.get("docker_host") == os.environ.get("DOCKER_HOST")
        and report.get("status") == "FAIL"
        and report.get("failure_type") == "TimeoutError"
        and report.get("active_check") == "success"
        and report.get("checks", {}).get("postgres") == "PASS"
        and report["checks"].get("success") == "FAIL"
        and all(
            report["checks"].get("production-" + mode, {}).get("status") == "PASS"
            for mode in ("probe", "test", "timeout")
        )
        and report.get("cleanup") == "NOT VERIFIED"
        and report.get("terminal_state") == "NOT VERIFIED"
        and report.get("uncertain_creates") == []
        and "recovery_outcome" not in report
        and re.fullmatch(r"[a-f0-9]{32}", run_id) is not None,
        "unsupported or already attempted recovery",
    )
    ids = report["dispatches"]
    require(
        len(ids) == len(set(ids)) == 4
        and all(re.fullmatch(r"[a-f0-9]{32}", d) for d in ids),
        "unexpected dispatch inventory",
    )
    dispatch_id = ids[-1]
    require(
        report.get("retained_engine_pins") == [f"fixture-fences/{dispatch_id}.engine"]
        and report.get("active_stage")
        == {"dispatch_id": dispatch_id, "stage": "publish"},
        "unexpected retained pin",
    )
    prefix = f"wfc-e2e-{run_id}"
    auth = f"agent-workflow-codex-auth-e2e-{run_id}"
    expected = (
        {
            ("image", prefix + ":" + key)
            for key in (
                "trusted-git",
                "agent-runtime",
                "trusted-fixture",
                "runtime-fixture",
            )
        }
        | {
            ("container", prefix + "-" + key)
            for key in (
                "trusted-git-conformance",
                "agent-runtime-conformance",
                "postgres",
            )
        }
        | {("network", prefix + "-pg"), ("volume", auth)}
    )
    resources = report["resources"]
    require(
        report["auth_volume"] == auth
        and len(resources) == len(expected)
        and {(r["kind"], r["name"]) for r in resources} == expected
        and all(r["id"] and r["cleaned"] is False for r in resources),
        "unexpected resource inventory",
    )
    stages = report["stages"]
    expected_launches = {}
    for d, modes in zip(
        ids,
        (("probe",), ("test",), ("test",), ("prepare", "code", "test", "publish")),
        strict=True,
    ):
        records = stages[d]
        require(
            [r["stage"] for r in records] == list(modes), "unexpected stage history"
        )
        for record in records:
            require(
                record["isolation"] == "PASS"
                and record["running"] is False
                and record["exit_code"] == (124 if d == ids[2] else 0)
                and not record["startup_error"]
                and not record["oom_killed"],
                "unconfirmed stage outcome",
            )
            expected_launches[f"my-wfc-{d}-{record['stage']}"] = record["id"]
    launches = report["launches"]
    require(
        len(launches) == len(expected_launches)
        and {r["name"]: r["id"] for r in launches} == expected_launches
        and all(re.fullmatch(r"[a-f0-9]{64}", r["id"]) for r in launches),
        "unconfirmed launch identity",
    )
    for launch in launches:
        path = Path(launch["workspace"])
        require(
            path.is_relative_to(scratch) and path.resolve(strict=True) == path,
            "unsafe launch workspace",
        )
    # Restore the journal without invoking Engine.__init__ (which creates a new run).
    engine = Engine.__new__(Engine)
    engine.scratch, engine.daemon_id = scratch, report["daemon_id"]
    engine.host, engine.run_id, engine.auth_volume = report["docker_host"], run_id, auth
    engine.resources, engine.dispatches, engine.launches = resources, ids, launches
    engine.report = report
    return engine, dispatch_id


def verified_database(engine: Engine, postgres_image: str) -> str:
    metadata = {}
    for resource in engine.resources:
        data = engine.inspect(resource["kind"], resource["name"])
        engine.owned(resource, data)
        metadata[resource["name"]] = data
    prefix = f"wfc-e2e-{engine.run_id}"
    network = metadata[prefix + "-pg"]
    require(
        network.get("Driver") == "bridge" and network.get("Internal") is False,
        "fixture PG network differs",
    )
    for key, tag in (
        ("trusted_git", "trusted-fixture"),
        ("agent_runtime", "runtime-fixture"),
    ):
        require(
            metadata[prefix + ":" + tag]["Id"] == engine.report["derived_images"][key],
            "derived image mismatch",
        )
    pg = metadata[prefix + "-postgres"]
    require(
        pg["State"]["Running"] is True
        and pg["Image"] == engine.report["postgres_image_id"]
        and engine.inspect("image", postgres_image)["Id"] == pg["Image"],
        "disposable PG identity differs",
    )
    settings = pg["NetworkSettings"]
    bindings = settings["Ports"]["5432/tcp"]
    require(
        set(settings["Networks"]) == {prefix + "-pg"}
        and len(bindings) == 1
        and bindings[0]["HostIp"] == "127.0.0.1",
        "PG binding differs",
    )
    port = bindings[0]["HostPort"]
    require(
        port.isascii() and port.isdecimal() and 1 <= int(port) <= 65535,
        "invalid fixture port",
    )
    env = dict(item.split("=", 1) for item in pg["Config"]["Env"])
    password = env.get("POSTGRES_PASSWORD", "")
    require(
        env.get("POSTGRES_USER") == "fixture"
        and env.get("POSTGRES_DB") == "workflow_test"
        and re.fullmatch(r"[a-f0-9]{32}", password),
        "not the disposable fixture database",
    )
    return f"postgresql+psycopg://fixture:{password}@127.0.0.1:{port}/workflow_test"


def verify_publication(engine: Engine, dispatch_id: str, head: str) -> dict:
    stage = engine.scratch / "E2E-success/.runtime/dispatch" / dispatch_id
    receipt = json.loads(
        private_file(stage / "result.json", engine.scratch).read_text()
    )
    require(
        receipt.get("task_id") == "E2E-success"
        and receipt.get("repository") == "builacviet/agent-workflow"
        and receipt.get("branch") == "codex/E2E-success"
        and receipt.get("pr_url")
        == "https://github.com/builacviet/agent-workflow/pull/1"
        and receipt.get("head_sha") == head
        and re.fullmatch(r"[a-f0-9]{40}", receipt.get("input_sha", ""))
        and receipt["base_sha"] == receipt["input_sha"],
        "publication receipt differs from Owner evidence",
    )
    remote = stage / "remote.git"
    require(
        remote.resolve(strict=True) == remote and remote.is_dir(), "unsafe remote path"
    )
    git = ["git", "-c", "safe.directory=" + str(remote), "-C", str(remote)]
    actual = (
        command([*git, "rev-parse", "refs/heads/codex/E2E-success"]).decode().strip()
    )
    parent = command([*git, "rev-parse", head + "^"]).decode().strip()
    require(
        actual == head and parent == receipt["input_sha"],
        "disposable Git evidence differs",
    )
    return receipt


def reconcile(engine: Engine, dispatch_id: str, dsn: str, receipt: dict) -> None:
    from sqlalchemy import text

    identity = DispatchIdentity(1, 2, "fixture-app", 123)
    config = runtime_config(
        engine,
        engine.report["derived_images"]["trusted_git"],
        engine.report["derived_images"]["agent_runtime"],
        pem=private_file(engine.scratch / "synthetic.pem", engine.scratch),
    )
    with PostgresFactory.open(AppConfig(pg_runtime_dsn=dsn)) as factory:
        ledger = PostgresDispatchLedger(
            factory, role="dev", phase="code", identity=identity
        )
        leadership = PostgresLeadershipLock(factory, LeadershipDomain.CONTROLLER)
        require(leadership.try_acquire(), "fixture Controller is active")
        try:
            with factory.transaction() as connection:
                rows = connection.execute(
                    text("""
                    SELECT d.dispatch_id, d.task_id, d.status, d.slot, d.input_sha,
                           d.result_sha, d.role, d.phase, d.github_app_id,
                           d.github_installation_id, d.github_app_slug, d.github_bot_id,
                           t.current_head_sha
                    FROM agent_dispatches d JOIN tasks t ON t.task_id=d.task_id
                """)
                ).all()
            require(
                rows
                == [
                    (
                        dispatch_id,
                        "E2E-success",
                        "BLOCKED",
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
                ],
                "fixture dispatch state differs",
            )
            runtime = make_runtime(
                engine,
                config,
                ledger,
                leadership.is_held,
                engine.scratch / "fixture-fences",
            )
            require(
                runtime.sandbox.recovery_engine(dispatch_id)
                == (engine.host, engine.daemon_id),
                "original Docker pin differs",
            )
            require(
                not ledger.is_pre_launch(dispatch_id),
                "publication conflicts with prelaunch state",
            )
            # Previously stopped production stages must remain absent. Recovery
            # never adopts or deletes another dispatch's unexpected containers.
            names = engine.inventory("container")
            for completed in engine.dispatches[:-1]:
                require(
                    not any(name.startswith(f"my-wfc-{completed}-") for name in names),
                    "completed production stage reappeared",
                )
            # Write recovery intent before effects. Partial failures require manual
            # reconciliation, not automatic retry or another publication.
            engine.report["recovery_outcome"] = {
                "status": "NOT VERIFIED",
                "published_head": receipt["head_sha"],
            }
            engine.save()
            runtime.reconcile(dispatch_id)
            require(leadership.is_held(), "fixture leadership lost")
            ledger.acknowledge(dispatch_id)
            with factory.transaction() as connection:
                row = connection.execute(
                    text(
                        "SELECT status, slot FROM agent_dispatches WHERE dispatch_id=:id"
                    ),
                    {"id": dispatch_id},
                ).one()
            require(tuple(row) == ("ACKNOWLEDGED", None), "acknowledgement unconfirmed")
            runtime.release_engine(dispatch_id)
            engine.report["recovery_outcome"]["dispatch_status"] = "ACKNOWLEDGED"
            engine.save()
        finally:
            leadership.release()


def main() -> int:
    scratch, source, head, postgres_image = sys.argv[1:]
    engine = None

    def expired(signum, frame):
        raise TimeoutError("fixture recovery budget exceeded")

    signal.signal(signal.SIGALRM, expired)
    signal.alarm(600)
    try:
        require(
            re.fullmatch(r"[a-f0-9]{40}", head) is not None, "exact Git HEAD required"
        )
        engine, dispatch_id = restore(Path(scratch), source)
        receipt = verify_publication(engine, dispatch_id, head)
        dsn = verified_database(engine, postgres_image)
        reconcile(engine, dispatch_id, dsn, receipt)
        require(engine.cleanup(), "fixture cleanup unconfirmed")
        engine.report["recovery_outcome"]["status"] = "PASS"
        engine.save()
        print(
            "Fixture recovery PASS; original E2E remains FAIL. No publication replay."
        )
        return 0
    except Exception as error:
        if engine is not None and "recovery_outcome" in engine.report:
            engine.report["recovery_outcome"]["failure_type"] = type(error).__name__
            engine.save()
        print("Fixture recovery NOT VERIFIED: " + type(error).__name__)
        return 1
    finally:
        signal.alarm(0)


if __name__ == "__main__":
    raise SystemExit(main())
