"""Unit tests for trusted_git cache reuse, batch snapshot, and substep timing logs."""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.runtime.phase_telemetry import (
    StageSubstepTimings,
    emit_phase_substeps,
    parse_stage_timings,
)
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime
from agent_workflow.workers.trusted_git import main as trusted_main
from agent_workflow.workers.trusted_git.application.contracts import (
    PrepareContext,
    PrepareRequest,
    PublicationReceipt,
    PublicationSelection,
    PublishContext,
    PublishRequest,
)
from agent_workflow.workers.trusted_git.application.prepare import PrepareUseCase
from agent_workflow.workers.trusted_git.application.publish import PublishUseCase
from agent_workflow.workers.trusted_git.infrastructure import repository


def _git_run(cwd: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.name=Tester",
            "-c",
            "user.email=tester@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-C",
            str(cwd),
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _create_bare_remote(
    tmp_path: Path, branch: str = "codex/sh-06-6"
) -> tuple[Path, str, str]:
    remote = tmp_path / "remote.git"
    remote.mkdir()
    _git_run(remote, "init", "--bare")

    work = tmp_path / "seed"
    work.mkdir()
    _git_run(work, "init")
    (work / "src").mkdir()
    (work / "src/app.py").write_text("print('v1')\n", encoding="utf-8")
    (work / "scripts").mkdir()
    (work / "scripts/run.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    (work / "scripts/run.sh").chmod(0o755)
    (work / "old.txt").write_text("remove me in round 2\n", encoding="utf-8")
    _git_run(work, "add", ".")
    _git_run(work, "commit", "-m", "base")
    _git_run(work, "branch", "-M", branch)
    base_sha = _git_run(work, "rev-parse", "HEAD")
    _git_run(work, "remote", "add", "origin", str(remote))
    _git_run(work, "push", "origin", f"refs/heads/{branch}")

    (work / "src/app.py").write_text("print('v2')\n", encoding="utf-8")
    (work / "old.txt").unlink()
    _git_run(work, "add", "-A")
    _git_run(work, "commit", "-m", "round2")
    round2_sha = _git_run(work, "rev-parse", "HEAD")
    _git_run(work, "push", "origin", f"refs/heads/{branch}")
    return remote, base_sha, round2_sha


def _patch_local_git_auth(monkeypatch: pytest.MonkeyPatch, remote: Path) -> None:
    def fake_git_auth(_app, repo: Path, *args: str, extra_config=()):
        rewritten = [str(remote) if arg == "origin" else arg for arg in args]
        cfg: list[str] = []
        for item in extra_config:
            cfg.extend(["-c", item])
        return repository.command(
            ["git", "-c", "core.hooksPath=/dev/null", *cfg, "-C", str(repo), *rewritten]
        )

    monkeypatch.setattr(repository, "git_auth", fake_git_auth)


def test_git_workspace_reuses_clean_cache_across_dispatches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    branch = "codex/sh-06-6"
    remote, base_sha, round2_sha = _create_bare_remote(tmp_path, branch)
    _patch_local_git_auth(monkeypatch, remote)

    # Reset remote branch back to base_sha for round 1, then advance for round 2.
    _git_run(remote, "update-ref", f"refs/heads/{branch}", base_sha)

    cache_dir = tmp_path / "git-cache"
    cache_dir.mkdir()
    app = SimpleNamespace(identity=lambda: ("bot", "bot@example.invalid"))
    context = PrepareContext(REPOSITORY, branch, base_sha)

    stage1 = tmp_path / "stage1"
    stage1.mkdir()
    ws1 = repository.GitWorkspace(app, stage1, cache_dir=cache_dir)
    ws1.prepare(context, base_sha)

    assert ws1.last_cache_hit is False
    assert set(ws1.last_timings) == {"fetch_ms", "checkout_ms", "snapshot_ms"}
    assert (stage1 / "source/src/app.py").read_text(encoding="utf-8") == "print('v1')\n"
    assert (stage1 / "source/old.txt").exists()
    assert ((stage1 / "source/scripts/run.sh").stat().st_mode & 0o111) != 0
    assert not (stage1 / "source/.git").exists()
    assert not (stage1 / "source/.secret").exists()

    # Round 2: advance remote branch to round2_sha, reuse the same cache_dir.
    _git_run(remote, "update-ref", f"refs/heads/{branch}", round2_sha)
    stage2 = tmp_path / "stage2"
    stage2.mkdir()
    ws2 = repository.GitWorkspace(app, stage2, cache_dir=cache_dir)
    ws2.prepare(context, round2_sha)

    assert ws2.last_cache_hit is True
    assert set(ws2.last_timings) == {"fetch_ms", "checkout_ms", "snapshot_ms"}
    assert (stage2 / "source/src/app.py").read_text(encoding="utf-8") == "print('v2')\n"
    assert not (stage2 / "source/old.txt").exists()
    assert not (stage2 / "source/.git").exists()
    assert (
        _git_run(stage2 / "repo", "remote", "get-url", "origin")
        == f"https://github.com/{REPOSITORY}.git"
    )


def test_git_workspace_invalidates_cache_on_base_sha_or_branch_mismatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    branch = "codex/sh-06-6"
    remote, base_sha, round2_sha = _create_bare_remote(tmp_path, branch)
    _patch_local_git_auth(monkeypatch, remote)

    cache_dir = tmp_path / "git-cache"
    cache_dir.mkdir()
    app = SimpleNamespace(identity=lambda: ("bot", "bot@example.invalid"))

    stage1 = tmp_path / "stage1"
    stage1.mkdir()
    ws1 = repository.GitWorkspace(app, stage1, cache_dir=cache_dir)
    ws1.prepare(PrepareContext(REPOSITORY, branch, base_sha), round2_sha)
    assert ws1.last_cache_hit is False

    # Different base_sha must NOT reuse stale cache metadata.
    stage2 = tmp_path / "stage2"
    stage2.mkdir()
    ws2 = repository.GitWorkspace(app, stage2, cache_dir=cache_dir)
    ws2.prepare(PrepareContext(REPOSITORY, branch, round2_sha), round2_sha)
    assert ws2.last_cache_hit is False
    meta = json.loads((cache_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["base_sha"] == round2_sha


def test_git_workspace_cache_fails_closed_on_symlinks_and_moved_remote(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    branch = "codex/sh-06-6"
    remote, base_sha, round2_sha = _create_bare_remote(tmp_path, branch)
    _patch_local_git_auth(monkeypatch, remote)
    app = SimpleNamespace(identity=lambda: ("bot", "bot@example.invalid"))
    context = PrepareContext(REPOSITORY, branch, base_sha)

    # 1. Symlinked cache_dir -> RuntimeAdmissionError
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    sym_cache = tmp_path / "sym-cache"
    try:
        sym_cache.symlink_to(real_dir, target_is_directory=True)
    except OSError:
        pytest.skip("host symlink privilege unavailable")
    stage = tmp_path / "stage"
    stage.mkdir()
    with pytest.raises(RuntimeAdmissionError, match="unsafe git cache directory"):
        repository.GitWorkspace(app, stage, cache_dir=sym_cache).prepare(
            context, round2_sha
        )

    # 2. Symlinked repo.git inside cache_dir -> RuntimeAdmissionError
    bad_cache = tmp_path / "bad-cache"
    bad_cache.mkdir()
    (bad_cache / "repo.git").symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(RuntimeAdmissionError, match="unsafe git cache"):
        repository.GitWorkspace(app, stage, cache_dir=bad_cache).prepare(
            context, round2_sha
        )

    # 3. Remote SHA mismatch -> RuntimeContractError
    good_cache = tmp_path / "good-cache"
    good_cache.mkdir()
    with pytest.raises(RuntimeContractError, match="remote moved during worker fetch"):
        repository.GitWorkspace(app, stage, cache_dir=good_cache).prepare(
            context, base_sha
        )


def test_docker_runtime_prepare_git_cache_dir_security_and_non_dispatch_skip(
    tmp_path: Path,
) -> None:
    dispatch_stage = tmp_path / ".runtime" / "dispatch" / ("a" * 32)
    dispatch_stage.mkdir(parents=True)
    cache_dir = DockerRuntime._prepare_git_cache_dir(dispatch_stage)
    assert cache_dir == tmp_path / ".runtime" / "git-cache"
    assert cache_dir.is_dir()

    # Non-dispatch path returns None cleanly.
    plain_stage = tmp_path / "plain-stage"
    plain_stage.mkdir()
    assert DockerRuntime._prepare_git_cache_dir(plain_stage) is None

    # Symlinked git-cache fails closed.
    bad_worktree = tmp_path / "bad-wt"
    bad_stage = bad_worktree / ".runtime" / "dispatch" / ("b" * 32)
    bad_stage.mkdir(parents=True)
    try:
        (bad_worktree / ".runtime" / "git-cache").symlink_to(
            plain_stage, target_is_directory=True
        )
    except OSError:
        pytest.skip("host symlink privilege unavailable")
    with pytest.raises(RuntimeAdmissionError, match="unsafe git cache directory"):
        DockerRuntime._prepare_git_cache_dir(bad_stage)


def test_prepare_and_publish_use_cases_record_substep_timings_and_emit_marker(
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_sha = "a" * 40
    head_sha = "b" * 40
    branch = "codex/sh-06-6"

    class _FakePrepareWorkspace:
        last_timings = {"fetch_ms": 12.3, "checkout_ms": 4.5, "snapshot_ms": 6.7}
        last_cache_hit = True

        def prepare(self, _ctx, _sha) -> None:
            return None

    prep_ws = _FakePrepareWorkspace()
    prep = PrepareUseCase(
        identity=lambda: ("bot", "bot@example.invalid"),
        verify=lambda *_args: None,
        prepare_source=prep_ws.prepare,
        ensure_branch=lambda *_args: None,
    )
    prep.execute(PrepareRequest(PrepareContext(REPOSITORY, branch, base_sha), base_sha))
    assert prep.last_cache_hit is True
    for key in (
        "identity_ms",
        "ensure_branch_ms",
        "verify_ms",
        "fetch_ms",
        "checkout_ms",
        "snapshot_ms",
    ):
        assert key in prep.last_timings

    pub_ws = SimpleNamespace(
        last_timings={
            "baseline_snapshot_ms": 3.1,
            "diff_ms": 2.2,
            "stage_ms": 1.5,
            "commit_ms": 4.0,
            "push_ms": 15.0,
        },
        collect=lambda _sha, _paths: (),
        stage=lambda _entries: None,
        commit=lambda _task: head_sha,
        push=lambda _branch: None,
    )
    pub = PublishUseCase(
        client=SimpleNamespace(
            select=lambda _b: PublicationSelection(1),
            publish=lambda *_args: PublicationReceipt(
                1, f"https://github.com/{REPOSITORY}/pull/1"
            ),
        ),
        workspace=pub_ws,
        writable=lambda *_args: True,
        verify=lambda *_args: None,
    )
    pub.execute(
        PublishRequest(
            PublishContext(REPOSITORY, branch, base_sha, "SH-06-6", ("src",)),
            base_sha,
            ("src", ".handoff/SH-06-6.md"),
            ".handoff/SH-06-6.md",
            "pytest passed",
        )
    )
    for key in (
        "collect_ms",
        "baseline_snapshot_ms",
        "diff_ms",
        "stage_ms",
        "pr_select_ms",
        "commit_ms",
        "verify_pre_push_ms",
        "push_ms",
        "verify_post_push_ms",
        "pr_ms",
    ):
        assert key in pub.last_timings

    trusted_main._emit_stage_timings(
        "prepare", prep.last_timings, cache_hit=prep.last_cache_hit
    )
    err = capsys.readouterr().err
    parsed = parse_stage_timings(err.encode("utf-8"))
    assert parsed is not None
    assert parsed.phase == "prepare"
    assert parsed.cache_hit is True
    assert parsed.substeps["fetch_ms"] == 12.3


def test_parse_stage_timings_and_emit_phase_substeps(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert parse_stage_timings(None) is None
    assert parse_stage_timings(b"no marker here") is None
    assert (
        parse_stage_timings(
            b'WFC_STAGE_TIMINGS: {"phase": "code", "substeps": {"a": 1}}'
        )
        is None
    )
    assert (
        parse_stage_timings(
            b'WFC_STAGE_TIMINGS: {"phase": "publish", "substeps": {"push_ms": -1}}'
        )
        is None
    )

    timings = StageSubstepTimings(
        phase="prepare",
        substeps={"fetch_ms": 42.5, "snapshot_ms": 11.0},
        cache_hit=True,
    )
    test_logger = logging.getLogger("test.phase_substep")
    with caplog.at_level(logging.INFO, logger="test.phase_substep"):
        emit_phase_substeps(
            test_logger,
            task_id="SH-06-6",
            dispatch_id="d" * 32,
            round_num=2,
            timings=timings,
        )
    assert len(caplog.records) == 2
    first = caplog.records[0]
    assert first.event == "phase_substep"
    assert first.phase == "prepare"
    assert first.substep == "fetch"
    assert first.duration_ms == 42.5
    assert first.cache_hit is True
    assert "phase_substep task_id=SH-06-6" in first.message
    assert "substep=fetch duration_ms=42.5 cache_hit=True" in first.message
