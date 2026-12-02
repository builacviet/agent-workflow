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
        "--docker-host", required=True, help="Dedicated disposable local unix socket"
    )
    parser.add_argument(
        "--daemon-id", required=True, help="Owner-verified disposable daemon ID"
    )
    parser.add_argument(
        "--postgres-image", required=True, help="Owner-approved postgres@sha256:digest"
    )
    parser.add_argument("--authorize-disposable-engine", action="store_true")
    args = parser.parse_args()
    if (
        not re.fullmatch(r"[a-f0-9]{40}", args.expected_head)
        or sys.platform != "linux"
        or not args.authorize_disposable_engine
        or not re.fullmatch(r"unix:///[A-Za-z0-9_./-]+", args.docker_host)
        or args.docker_host
        in {"unix:///var/run/docker.sock", "unix:///run/docker.sock"}
        or ".." in Path(args.docker_host.removeprefix("unix://")).parts
        or not re.fullmatch(r"[A-Za-z0-9:._-]{8,180}", args.daemon_id)
        or not re.fullmatch(r"postgres@sha256:[a-f0-9]{64}", args.postgres_image)
    ):
        parser.error(
            "explicit isolated Linux engine authorization and immutable PostgreSQL digest required"
        )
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
    try:
        archive = scratch / "source.tar"
        archive.write_bytes(git("archive", "--format=tar", sha))
        source = scratch / "source"
        source.mkdir()
        extract_source(archive, source)
        archive.unlink()
        env = clean_environment()
        env.update({"DOCKER_HOST": args.docker_host, "PYTHONPATH": str(source / "src")})
        result = subprocess.run(
            [
                sys.executable,
                str(source / "tests/e2e/worker_runtime/harness.py"),
                "--scratch",
                str(scratch),
                "--source-sha",
                sha,
                "--daemon-id",
                args.daemon_id,
                "--postgres-image",
                args.postgres_image,
            ],
            env=env,
            timeout=3600,
        )
        return result.returncode
    except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt):
        # Do not expose subprocess stderr, environment values or exception payloads.
        try:
            report = json.loads(report_path.read_text())
        except (OSError, ValueError):
            pass
        report_path.write_text(
            json.dumps(
                {
                    **report,
                    "status": "FAIL",
                    "wrapper_failure": True,
                    "recovery": "Inspect retained journal and last active check; no automatic replay or broad cleanup",
                },
                indent=2,
            )
            + "\n"
        )
        return 1
    finally:
        print(f"Nonsecret E2E report and recovery journal: {scratch}")


if __name__ == "__main__":
    raise SystemExit(main())
