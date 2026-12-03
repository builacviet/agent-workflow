"""Offline tests for the manual local verification boundary."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import verify_local as verify


@pytest.fixture
def attempt(tmp_path):
    env = verify.private_environment(tmp_path)
    result = verify.Attempt(tmp_path, env)
    yield result
    if tmp_path.exists():
        result.cleanup()


def test_environment_excludes_ambient_credentials(monkeypatch, tmp_path):
    for key in (
        "PG_TEST_DSN",
        "PGHOSTADDR",
        "GITHUB_TOKEN",
        "NOTION_CODER_TOKEN",
        "PIP_INDEX_URL",
    ):
        monkeypatch.setenv(key, "synthetic-ambient")
    env = verify.private_environment(tmp_path)
    assert "synthetic-ambient" not in env.values()
    assert env["HOME"] == str(tmp_path / "home")
    assert env["PIP_CONFIG_FILE"] == os.devnull
    assert env["TMPDIR"] == str(tmp_path / "tmp")


def test_git_root_is_rejected(tmp_path):
    (tmp_path / ".git").mkdir()
    with pytest.raises(verify.VerificationError, match="outside Git roots"):
        verify.outside_git(tmp_path / "child")


def test_candidate_validation_pins_commit_and_rejects_dirty(tmp_path):
    work = tmp_path / "repo"
    work.mkdir()
    env = verify.private_environment(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=work, env=env, check=True)
    (work / "file").write_text("initial")
    subprocess.run(["git", "add", "file"], cwd=work, env=env, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        cwd=work,
        env=env,
        check=True,
    )
    sha = verify.git(work, env, "rev-parse", "HEAD")
    verify.validate_candidate(work, env, sha, sha)
    with pytest.raises(verify.VerificationError, match="HEAD does not match"):
        verify.validate_candidate(work, env, sha, "a" * 40)
    (work / "file").write_text("dirty")
    with pytest.raises(verify.VerificationError, match="committed and clean"):
        verify.validate_candidate(work, env, sha, sha)


def test_run_records_exit_and_releases_process(attempt):
    assert (
        attempt.run(
            "success",
            [sys.executable, "-c", "print('ok')"],
            cwd=attempt.root,
            quiet=True,
        ).strip()
        == "ok"
    )
    assert not attempt.processes
    assert not attempt.records


def test_failed_step_does_not_print_captured_secrets(attempt, capsys):
    with pytest.raises(verify.VerificationError, match="exit 7"):
        attempt.run(
            "failure",
            [
                sys.executable,
                "-c",
                "import sys; print('synthetic-secret'); sys.exit(7)",
            ],
            cwd=attempt.root,
            quiet=True,
        )
    assert not attempt.processes
    assert "synthetic-secret" not in capsys.readouterr().out


def test_timeout_stops_owned_child(attempt):
    with pytest.raises(verify.VerificationError, match="timed out"):
        attempt.run(
            "timeout",
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=attempt.root,
            timeout=1,
            quiet=True,
        )
    assert not attempt.processes


def test_cleanup_stops_owned_server_and_removes_directory(attempt):
    child = attempt.start(
        "postgres",
        [sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=attempt.root,
        env=attempt.env,
    )
    attempt.cleanup()
    assert child.poll() is not None
    assert not attempt.root.exists()


def test_cleanup_preserves_ambiguous_launch(attempt):
    attempt.pending = "postgres"
    attempt._write_state()
    with pytest.raises(verify.VerificationError, match="Cleanup uncertain"):
        attempt.cleanup()
    assert (attempt.root / "state.json").is_file()
    attempt.pending = None


def test_missing_pg_tool_fails_closed(monkeypatch, attempt):
    monkeypatch.setattr(verify, "PG_BIN", Path(attempt.root / "missing"))
    monkeypatch.setattr(verify.os, "getuid", lambda: 1000)
    with pytest.raises(verify.VerificationError, match="Missing PostgreSQL 16 tool"):
        verify.check_tools(attempt.env)


def test_loopback_port_is_positive():
    assert 0 < verify.loopback_port() < 65536


def test_pg_steps_match_hosted_groups(monkeypatch, attempt):
    calls = []
    monkeypatch.setattr(
        verify, "start_postgres", lambda _: {"PG_TEST_DSN": "synthetic"}
    )
    monkeypatch.setattr(
        verify,
        "pytest_step",
        lambda _a, _s, _p, label, paths, **kwargs: calls.append(
            (label, paths, kwargs["env"])
        ),
    )
    monkeypatch.setattr(
        attempt,
        "run",
        lambda label, _argv, **kwargs: calls.append((label, kwargs["env"])),
    )
    monkeypatch.setattr(attempt, "stop", lambda label: calls.append(("stop", label)))
    verify.postgres_checks(attempt, attempt.root, "python")
    assert calls[0] == ("migrate", {"PG_TEST_DSN": "synthetic"})
    assert tuple(entry[1][0] for entry in calls[1:-2]) == verify.PG_TESTS
    assert calls[-2] == ("migrate_idempotent", {"PG_TEST_DSN": "synthetic"})
    assert calls[-1] == ("stop", "postgres")


def test_python_checks_accept_tracked_runtime_directory(monkeypatch, attempt):
    snapshot = attempt.root / "source"
    runtime = snapshot / ".runtime"
    runtime.mkdir(parents=True)
    example = runtime / "README.md"
    example.write_text("tracked")
    monkeypatch.setattr(attempt, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(verify, "pytest_step", lambda *args, **kwargs: None)
    verify.python_checks(attempt, snapshot, "python", "base", "head")
    assert example.read_text() == "tracked"
    for name in ("controller-mcp.env", "controller-webhook.env", "ngrok.env"):
        assert (runtime / name).read_bytes() == b""


def test_python_checks_refuse_existing_runtime_env(monkeypatch, attempt):
    snapshot = attempt.root / "source"
    runtime = snapshot / ".runtime"
    runtime.mkdir(parents=True)
    existing = runtime / "controller-mcp.env"
    existing.write_text("synthetic-existing")
    monkeypatch.setattr(attempt, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(verify, "pytest_step", lambda *args, **kwargs: None)
    with pytest.raises(FileExistsError):
        verify.python_checks(attempt, snapshot, "python", "base", "head")
    assert existing.read_text() == "synthetic-existing"
