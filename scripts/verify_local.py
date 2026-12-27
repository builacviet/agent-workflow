"""Verify a committed Agent Workflow candidate with disposable local resources.

Development tooling only. This is not a product runtime or an authorization grant.
Docker-dependent checks still require hosted CI; no Docker engine is used here.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PG_BIN = Path("/usr/lib/postgresql/16/bin")
PG_TESTS = (
    "tests/integration/postgres/test_pg_migrations.py",
    "tests/integration/postgres/test_pg_connection.py",
    "tests/integration/postgres/test_pg_leadership.py",
    "tests/integration/postgres/test_pg_workflow_adapter.py",
    "tests/integration/postgres/test_pg_dispatch_adapter.py",
    "tests/integration/postgres/test_pg_webhook_adapter.py",
    "tests/integration/postgres/test_pg_ci_state.py",
    "tests/integration/postgres",
)
EXTRAS = ".[test,mcp,postgres,quality]"
DB_NAME = "workflow_test"
DB_ROLE = "verify_test"
ADMIN_ROLE = "verify_admin"


class VerificationError(RuntimeError):
    """The attempt cannot establish a required verification result."""


def outside_git(path: Path) -> None:
    path = path.resolve()
    if any((parent / ".git").exists() for parent in (path, *path.parents)):
        raise VerificationError("Temporary resources must be outside Git roots")


def private_environment(root: Path) -> dict[str, str]:
    """Do not forward ambient database, publication or package credentials."""
    home = root / "home"
    temp = root / "tmp"
    home.mkdir(mode=0o700)
    temp.mkdir(mode=0o700)
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "TMPDIR": str(temp),
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "PIP_CONFIG_FILE": os.devnull,
        "PIP_NO_INPUT": "1",
        "PIP_NO_CACHE_DIR": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "PGCONNECT_TIMEOUT": "3",
    }


def git(cwd: Path, env: dict[str, str], *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        raise VerificationError("Git snapshot validation failed") from None
    return result.stdout.strip()


def validate_candidate(repo: Path, env: dict[str, str], base: str, head: str) -> None:
    for sha in (base, head):
        if re.fullmatch(r"[0-9a-f]{40}", sha) is None:
            raise VerificationError("Expected full lowercase commit SHA")
    if Path(git(repo, env, "rev-parse", "--show-toplevel")).resolve() != repo:
        raise VerificationError("Run from the assigned repository root")
    if git(repo, env, "rev-parse", "HEAD") != head:
        raise VerificationError("Candidate HEAD does not match")
    if git(repo, env, "status", "--porcelain", "--untracked-files=all"):
        raise VerificationError("Candidate must be committed and clean")
    if git(repo, env, "cat-file", "-t", base) != "commit":
        raise VerificationError("BASE is not a commit")
    git(repo, env, "merge-base", "--is-ancestor", base, head)


def process_identity(pid: int) -> dict[str, str | int]:
    """Record Linux birth identity for operator reconciliation, not a kill grant."""
    stat_text = Path(f"/proc/{pid}/stat").read_text()
    start = stat_text.rsplit(")", 1)[1].split()[19]
    return {
        "pid": pid,
        "start_ticks": start,
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "uid": os.getuid(),
    }


class Attempt:
    """Own one private directory and its explicitly launched processes."""

    def __init__(self, root: Path, env: dict[str, str]) -> None:
        self.root = root
        self.env = env
        self.processes: dict[str, subprocess.Popen[str]] = {}
        self.records: dict[str, dict[str, str | int]] = {}
        self.pending: str | None = None
        self._write_state()

    def _write_state(self) -> None:
        state = {
            "kind": "agent-workflow-local-verification",
            "root": str(self.root),
            "owner_uid": os.getuid(),
            "pending_launch": self.pending,
            "processes": self.records,
        }
        temporary = self.root / "state.new"
        temporary.write_text(json.dumps(state), encoding="utf-8")
        temporary.replace(self.root / "state.json")

    def start(
        self,
        label: str,
        argv: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        **kwargs,
    ) -> subprocess.Popen[str]:
        if label in self.processes:
            raise VerificationError("Duplicate process label")
        self.pending = label
        self._write_state()
        try:
            process = subprocess.Popen(
                argv,
                cwd=cwd,
                env=env,
                text=True,
                start_new_session=True,
                **kwargs,
            )
        except OSError:
            self.pending = None
            self._write_state()
            raise VerificationError(f"{label}: could not launch") from None
        self.processes[label] = process
        # A fast child may already have exited; its Popen object remains ours.
        try:
            self.records[label] = process_identity(process.pid)
        except FileNotFoundError:
            if process.poll() is None:
                raise
            self.records[label] = {"pid": process.pid, "state": "exited"}
        self.pending = None
        self._write_state()
        return process

    def stop(self, label: str) -> None:
        process = self.processes[label]
        if process.poll() is None:
            # The group was created by this attempt; never signal an ambient PID.
            with contextlib.suppress(ProcessLookupError):
                if label == "postgres":
                    # Fast shutdown is handled by the postmaster itself.
                    process.send_signal(signal.SIGINT)
                else:
                    os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
        # If a child remains in the group, preserve resources for reconciliation.
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            pass
        else:
            raise VerificationError(f"{label}: process group remains")
        del self.processes[label]
        self.records.pop(label, None)
        self._write_state()

    def run(
        self,
        label: str,
        argv: list[str],
        *,
        cwd: Path,
        env: dict[str, str] | None = None,
        timeout: int = 1200,
        input_text: str | None = None,
        quiet: bool = False,
    ) -> str:
        print(f"START {label}", flush=True)
        started = time.monotonic()
        process = self.start(
            label,
            argv,
            cwd=cwd,
            env=self.env if env is None else env,
            stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE if quiet else None,
            stderr=subprocess.PIPE if quiet else None,
        )
        try:
            stdout, _ = process.communicate(input_text, timeout=timeout)
            code = process.returncode
            print(
                f"END {label} exit={code} seconds={time.monotonic() - started:.2f}",
                flush=True,
            )
            if code != 0:
                raise VerificationError(f"{label}: exit {code}")
            return stdout or ""
        except subprocess.TimeoutExpired:
            raise VerificationError(f"{label}: timed out") from None
        finally:
            self.stop(label)

    def cleanup(self) -> None:
        # Continue stopping other owned children even if one stop fails.
        failed = False
        for label in reversed(tuple(self.processes)):
            try:
                self.stop(label)
            except (OSError, VerificationError, subprocess.SubprocessError):
                failed = True
        if failed or self.pending or self.processes:
            raise VerificationError("Cleanup uncertain; preserve attempt directory")
        shutil.rmtree(self.root)


def check_tools(env: dict[str, str]) -> str:
    if sys.version_info[:2] != (3, 11) or os.getuid() == 0:
        raise VerificationError("Require nonroot Python 3.11")
    for tool in ("postgres", "initdb", "psql", "pg_isready"):
        if not os.access(PG_BIN / tool, os.X_OK):
            raise VerificationError(f"Missing PostgreSQL 16 tool: {tool}")
    try:
        version = subprocess.check_output(
            [str(PG_BIN / "postgres"), "--version"],
            env=env,
            text=True,
            timeout=10,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        raise VerificationError("Cannot determine PostgreSQL version") from None
    if re.fullmatch(r"postgres \(PostgreSQL\) 16\..+", version) is None:
        raise VerificationError("Expected PostgreSQL major version 16")
    return version


def prepare_snapshot(
    attempt: Attempt, repo: Path, base: str, head: str
) -> tuple[Path, str]:
    env = attempt.env
    validate_candidate(repo, env, base, head)
    snapshot = attempt.root / "source"
    attempt.run(
        "clone_snapshot",
        ["git", "clone", "--no-local", "--no-checkout", "--", str(repo), str(snapshot)],
        cwd=attempt.root,
    )
    attempt.run(
        "checkout_snapshot", ["git", "checkout", "--detach", head], cwd=snapshot
    )
    validate_candidate(snapshot, env, base, head)
    venv = attempt.root / "venv"
    attempt.run(
        "create_venv", [sys.executable, "-m", "venv", str(venv)], cwd=attempt.root
    )
    python = str(venv / "bin" / "python")
    attempt.run(
        "install_candidate",
        [python, "-m", "pip", "install", "-e", EXTRAS],
        cwd=snapshot,
    )
    attempt.run("pip_check", [python, "-m", "pip", "check"], cwd=snapshot)
    attempt.run(
        "dependency_versions",
        [python, "-m", "pip", "list", "--format=json"],
        cwd=snapshot,
    )
    return snapshot, python


def pytest_step(
    attempt: Attempt,
    snapshot: Path,
    python: str,
    label: str,
    paths: tuple[str, ...] = (),
    *,
    env: dict[str, str] | None = None,
) -> None:
    basetemp = attempt.root / f"pytest-{label}"
    attempt.run(
        label,
        [
            python,
            "-m",
            "pytest",
            "-q",
            "-ra",
            "-p",
            "no:cacheprovider",
            "--basetemp",
            str(basetemp),
            *paths,
        ],
        cwd=snapshot,
        env=env,
    )


def python_checks(
    attempt: Attempt, snapshot: Path, python: str, base: str, head: str
) -> None:
    ruff_env = attempt.env | {
        "GITHUB_EVENT_NAME": "pull_request",
        "RUFF_PR_BASE_SHA": base,
        "RUFF_PR_HEAD_SHA": head,
    }
    attempt.run(
        "changed_ruff",
        [python, "scripts/ci_ruff_changed.py"],
        cwd=snapshot,
        env=ruff_env,
    )
    attempt.run(
        "compileall",
        [python, "-m", "compileall", "-q", "src", "tests", "alembic"],
        cwd=snapshot,
    )
    runtime = snapshot / ".runtime"
    if runtime.is_symlink():
        raise VerificationError("Snapshot runtime directory must not be a symlink")
    runtime.mkdir(mode=0o700, exist_ok=True)
    for name in ("controller-mcp.env", "controller-webhook.env", "ngrok.env"):
        (runtime / name).touch(mode=0o600, exist_ok=False)
    pytest_step(
        attempt,
        snapshot,
        python,
        "architecture",
        ("tests/policy/test_architecture_policy.py",),
    )
    # No ambient DSN or live Docker opt-in: mirror the hosted Python job.
    pytest_step(attempt, snapshot, python, "python_full")


def loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
        reservation.bind(("127.0.0.1", 0))
        return reservation.getsockname()[1]


def start_postgres(attempt: Attempt) -> dict[str, str]:
    data = attempt.root / "pgdata"
    socket_dir = attempt.root / "pgsocket"
    socket_dir.mkdir(mode=0o700)
    password_file = attempt.root / "initdb-password"
    password_file.write_text(secrets.token_hex(32) + "\n", encoding="ascii")
    password_file.chmod(0o600)
    try:
        attempt.run(
            "initdb",
            [
                str(PG_BIN / "initdb"),
                "-D",
                str(data),
                "--username",
                ADMIN_ROLE,
                "--auth-local=trust",
                "--auth-host=scram-sha-256",
                "--encoding=UTF8",
                "--no-locale",
                "--pwfile",
                str(password_file),
            ],
            cwd=attempt.root,
            timeout=90,
            quiet=True,
        )
    finally:
        password_file.unlink(missing_ok=True)
    # Trust is confined to the private Unix socket. TCP admits the test role
    # only, with a fresh password; there is no TCP superuser access.
    (data / "pg_hba.conf").write_text(
        f"local all {ADMIN_ROLE} trust\n"
        f"host {DB_NAME} {DB_ROLE} 127.0.0.1/32 scram-sha-256\n",
        encoding="ascii",
    )
    port = loopback_port()
    with (attempt.root / "postgres.log").open("w", encoding="utf-8") as log:
        server = attempt.start(
            "postgres",
            [
                str(PG_BIN / "postgres"),
                "-D",
                str(data),
                "-h",
                "127.0.0.1",
                "-p",
                str(port),
                "-k",
                str(socket_dir),
                "-c",
                "unix_socket_permissions=0700",
            ],
            cwd=attempt.root,
            env=attempt.env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise VerificationError("Owned PostgreSQL process exited during startup")
        try:
            ready = subprocess.run(
                [
                    str(PG_BIN / "pg_isready"),
                    "-h",
                    str(socket_dir),
                    "-p",
                    str(port),
                    "-U",
                    ADMIN_ROLE,
                    "-d",
                    "postgres",
                    "-t",
                    "1",
                ],
                env=attempt.env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
                check=False,
            )
        except subprocess.TimeoutExpired:
            continue
        if ready.returncode == 0:
            break
        time.sleep(0.2)
    else:
        raise VerificationError("Owned PostgreSQL did not become ready")

    password = secrets.token_hex(32)
    admin = [
        str(PG_BIN / "psql"),
        "-X",
        "-w",
        "-h",
        str(socket_dir),
        "-p",
        str(port),
        "-U",
        ADMIN_ROLE,
        "-d",
        "postgres",
        "-v",
        "ON_ERROR_STOP=1",
    ]
    attempt.run(
        "create_test_role_database",
        admin,
        cwd=attempt.root,
        input_text=(
            f"CREATE ROLE {DB_ROLE} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
            f"NOREPLICATION NOBYPASSRLS PASSWORD '{password}';\n"
            f"CREATE DATABASE {DB_NAME} OWNER {DB_ROLE};\n"
        ),
        timeout=20,
        quiet=True,
    )
    # Port allocation has a race: require authentication to this fresh role
    # and the exact loopback/database identity, never reuse another server.
    test_env = attempt.env | {"PGPASSWORD": password}
    identity = attempt.run(
        "verify_test_database",
        [
            str(PG_BIN / "psql"),
            "-X",
            "-w",
            "-h",
            "127.0.0.1",
            "-p",
            str(port),
            "-U",
            DB_ROLE,
            "-d",
            DB_NAME,
            "-At",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            (
                "SELECT current_database(), current_user, host(inet_server_addr()), "
                "rolsuper, rolcreatedb, rolcreaterole FROM pg_roles "
                "WHERE rolname = current_user"
            ),
        ],
        cwd=attempt.root,
        env=test_env,
        timeout=20,
        quiet=True,
    ).strip()
    if identity != f"{DB_NAME}|{DB_ROLE}|127.0.0.1|f|f|f":
        raise VerificationError("Unexpected test database identity or privileges")
    dsn = f"postgresql+psycopg://{DB_ROLE}:{password}@127.0.0.1:{port}/{DB_NAME}"
    return attempt.env | {"PG_TEST_DSN": dsn, "PG_MIGRATOR_DSN": dsn}


def postgres_checks(attempt: Attempt, snapshot: Path, python: str) -> None:
    env = start_postgres(attempt)
    migrate = [python, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"]
    attempt.run("migrate", migrate, cwd=snapshot, env=env)
    for index, path in enumerate(PG_TESTS):
        pytest_step(attempt, snapshot, python, f"pg-{index}", (path,), env=env)
    attempt.run("migrate_idempotent", migrate, cwd=snapshot, env=env)
    attempt.stop("postgres")


def _cancel(_signum: int, _frame: object) -> None:
    raise KeyboardInterrupt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    args = parser.parse_args()
    repo = Path.cwd().resolve()
    root: Path | None = None
    attempt: Attempt | None = None
    status = 2
    old_term = signal.signal(signal.SIGTERM, _cancel)
    try:
        parent = Path("/tmp").resolve()
        outside_git(parent)
        root = Path(tempfile.mkdtemp(prefix="aw-verify-", dir=parent))
        print(f"Attempt directory: {root}", flush=True)
        env = private_environment(root)
        attempt = Attempt(root, env)
        version = check_tools(env)
        print(f"BASE={args.base} HEAD={args.head} {version}", flush=True)
        snapshot, python = prepare_snapshot(attempt, repo, args.base, args.head)
        python_checks(attempt, snapshot, python, args.base, args.head)
        postgres_checks(attempt, snapshot, python)
        validate_candidate(repo, env, args.base, args.head)
        status = 0
    except KeyboardInterrupt:
        print("BLOCKED: verification interrupted", file=sys.stderr)
        status = 130
    except (OSError, VerificationError, subprocess.SubprocessError) as exc:
        # Never print subprocess argv, environment, raw database or credential errors.
        message = str(exc) if isinstance(exc, VerificationError) else type(exc).__name__
        print(f"BLOCKED: {message}", file=sys.stderr)
        status = 2
    finally:
        # Avoid a second terminal signal interrupting ordinary cleanup.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            if attempt is not None:
                attempt.cleanup()
                print("CLEANUP PASS", flush=True)
            elif root is not None:
                shutil.rmtree(root)
        except (OSError, VerificationError, subprocess.SubprocessError):
            print(f"CLEANUP BLOCKED: preserve {root}", file=sys.stderr)
            status = 2
        finally:
            signal.signal(signal.SIGINT, signal.default_int_handler)
            signal.signal(signal.SIGTERM, old_term)
    print("Docker-dependent checks: NOT VERIFIED locally", flush=True)
    if status == 0:
        print("LOCAL PYTHON/POSTGRES COMMANDS PASS; review counts/skips and hosted CI")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
