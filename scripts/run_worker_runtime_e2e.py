#!/usr/bin/env python3
"""Layer: Interfaces/CLI
Responsibility: Archive reviewed committed source and invoke Owner-local E2E fixtures.
Dependencies: Standard library, Git and test-only harness from the archived HEAD.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def clean_environment() -> dict[str, str]:
    """Never lend ambient credentials, PG settings, Docker context or Git config."""
    return {
        "PATH": os.defpath if "PATH" not in os.environ else os.environ["PATH"],
        "LANG": "C.UTF-8",
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def harness_environment(scratch: Path) -> dict[str, str]:
    """Provide writable Docker CLI state without borrowing the operator's home."""
    home = scratch / "home"
    home.mkdir(mode=0o700)
    docker_config = home / ".docker"
    docker_config.mkdir(mode=0o700)
    return {
        **clean_environment(),
        "HOME": str(home),
        "DOCKER_CONFIG": str(docker_config),
    }


def git(*args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(ROOT), *args],
        check=True,
        capture_output=True,
        timeout=30,
        env=clean_environment(),
    ).stdout


def extract_source(archive: Path, destination: Path) -> None:
    """Only ordinary committed files/directories, never links or traversal."""
    with tarfile.open(archive) as stream:
        members = stream.getmembers()
        names: set[str] = set()
        for member in members:
            parts = Path(member.name).parts
            if (
                not parts
                or Path(member.name).is_absolute()
                or ".." in parts
                or "\\" in member.name
                or member.name in names
                or not (member.isfile() or member.isdir())
            ):
                raise ValueError("unsafe committed archive member")
            names.add(member.name)
        # Do not restore archive owners, special mode bits, links or device nodes.
        # This also works on Python 3.11 versions predating tarfile.data_filter.
        for member in members:
            target = destination / member.name
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                source = stream.extractfile(member)
                if source is None:
                    raise ValueError("committed file has no content")
                with source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--expected-head", required=True, help="Exact HEAD reviewed by TL"
    )
    parser.add_argument(
        "--docker-host", required=True, help="Trusted shared local Unix socket"
    )
    parser.add_argument(
        "--postgres-image", required=True, help="Owner-approved postgres@sha256:digest"
    )
    parser.add_argument("--authorize-local-e2e", action="store_true")
    parser.add_argument("--recover-run", type=Path, help="Existing private failed run")
    parser.add_argument(
        "--expected-run-head", help="Exact source SHA of the failed run"
    )
    parser.add_argument("--published-head", help="Owner-confirmed disposable Git HEAD")
    args = parser.parse_args()
    if (
        not re.fullmatch(r"[a-f0-9]{40}", args.expected_head)
        or sys.platform != "linux"
        or not args.authorize_local_e2e
        or not re.fullmatch(r"unix:///[A-Za-z0-9_./-]+", args.docker_host)
        or ".." in Path(args.docker_host.removeprefix("unix://")).parts
        or not re.fullmatch(r"postgres@sha256:[a-f0-9]{64}", args.postgres_image)
    ):
        parser.error(
            "explicit local Linux E2E authorization and immutable PostgreSQL digest required"
        )
    if args.recover_run is not None:
        if not all(
            re.fullmatch(r"[a-f0-9]{40}", value or "")
            for value in (args.expected_run_head, args.published_head)
        ):
            parser.error(
                "recovery requires exact failed source and disposable Git HEAD"
            )
    elif args.expected_run_head is not None or args.published_head is not None:
        parser.error("recovery arguments require --recover-run")
    if git("status", "--porcelain", "--untracked-files=normal").strip():
        parser.error("commit the reviewed implementation and use a clean worktree")
    sha = git("rev-parse", "HEAD").decode().strip()
    if sha != args.expected_head:
        parser.error("HEAD differs from the exact TL-reviewed commit")
    scratch = Path(tempfile.mkdtemp(prefix="wfc-e2e-", dir="/var/tmp"))
    # Retained private journal/report is intentional, including on interrupts.
    report = {"source_sha": sha, "status": "NOT VERIFIED", "owner_local": True}
    report_path = scratch / "report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    if args.recover_run is None:
        print(f"Nonsecret E2E report and recovery journal: {scratch}", flush=True)
    else:
        print(f"Reviewed recovery source archive: {scratch}", flush=True)
        print(f"Existing E2E journal: {args.recover_run / 'report.json'}", flush=True)
    try:
        archive = scratch / "source.tar"
        archive.write_bytes(git("archive", "--format=tar", sha))
        source = scratch / "source"
        source.mkdir()
        extract_source(archive, source)
        archive.unlink()
        env = harness_environment(scratch)
        env.update(
            {
                "DOCKER_HOST": args.docker_host,
                "PYTHONPATH": os.pathsep.join(
                    (str(source / "src"), str(source / "tests"))
                ),
            }
        )
        if args.recover_run is not None:
            # Recovery code is archived from the exact reviewed current HEAD.
            # The old report, source and synthetic Git evidence stay in their run.
            os.execve(
                sys.executable,
                [
                    sys.executable,
                    str(source / "tests/e2e/worker_runtime/recover.py"),
                    str(args.recover_run),
                    args.expected_run_head,
                    args.published_head,
                    args.postgres_image,
                ],
                env,
            )
        # Replace this launcher: the archived host harness owns execution,
        # its alarm and its single report/recovery journal.
        os.execve(
            sys.executable,
            [
                sys.executable,
                str(source / "tests/e2e/worker_runtime/harness.py"),
                str(scratch),
                sha,
                args.postgres_image,
            ],
            env,
        )
    except (
        OSError,
        ValueError,
        subprocess.SubprocessError,
        KeyboardInterrupt,
    ) as error:
        # execve has not started the harness, so no Docker effects need recovery.
        report.update(status="FAIL", failure_type=type(error).__name__)
        report_path.write_text(json.dumps(report, indent=2) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
