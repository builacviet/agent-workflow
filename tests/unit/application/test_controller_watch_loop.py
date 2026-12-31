"""Unit tests for SH-02B-6 AC-01 & AC-02: Unified Controller Watch Loop and CLI --watch."""

from __future__ import annotations

import sys
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock

import pytest

from agent_workflow.app_config import (
    AppConfig,
    GitHubSettings,
    ResolvedControllerSettings,
    WorkerSettings,
    WorkerTaskSettings,
)
from agent_workflow.application.controller.run_watch_loop import WatchLoopConfig
from agent_workflow.application.dispatch.ports import BlockedDispatchSummary
from agent_workflow.application.dispatch.run_dispatch_pass import DispatchBlockedNotice
from agent_workflow.application.review.use_cases.run_review_pass import (
    RunReviewPassOutput,
)
from agent_workflow.interfaces.cli import controller_cli, watch_controller

DSN = "postgresql+psycopg://user:pass@localhost/test"
REPO = "builacviet/agent-workflow"


def _resolved_settings(*, with_worker: bool) -> ResolvedControllerSettings:
    app_config = AppConfig(pg_runtime_dsn=DSN)
    github = GitHubSettings(
        app_id=1,
        installation_id=2,
        app_slug="controller-app",
        bot_id=3,
        pem="/tmp/controller.pem",
    )
    worker = None
    if with_worker:
        worker = WorkerSettings(
            repository=REPO,
            scratch="/tmp/scratch",
            worktrees_root="/tmp/worktrees",
            tasks={
                "T-1": WorkerTaskSettings(
                    worktree="/tmp/worktrees/t-1",
                    write_paths=("src/agent_workflow/application/controller",),
                    handoff_path="/tmp/worktrees/t-1/handoff.json",
                )
            },
            timeout_seconds=300,
            app_id=10,
            installation_id=20,
            app_slug="worker-app",
            bot_id=30,
            pem="/tmp/worker.pem",
            provider="openai",
            agent_runtime_image_id="sha256:" + "a" * 64,
        )
    return ResolvedControllerSettings(
        app_config=app_config,
        controller=github,
        worker=worker,
    )


def test_watch_loop_opens_and_closes_each_step_scope_independently():
    ci_cfg = _resolved_settings(with_worker=False)
    dispatch_cfg = _resolved_settings(with_worker=True)
    open_scopes: list[str] = []
    trace: list[str] = []

    @contextmanager
    def compose_ci(_cfg):
        assert open_scopes == []
        open_scopes.append("ci")
        trace.append("enter:ci")
        try:
            uc = Mock()
            uc.execute.return_value = ()
            yield uc
        finally:
            open_scopes.remove("ci")
            trace.append("exit:ci")

    @contextmanager
    def compose_review(_cfg):
        assert open_scopes == []
        open_scopes.append("review")
        trace.append("enter:review")
        try:
            uc = Mock()
            uc.execute.return_value = RunReviewPassOutput(
                reviewed=True, task_id="T-1", verdict="APPROVED"
            )
            yield uc
        finally:
            open_scopes.remove("review")
            trace.append("exit:review")

    @contextmanager
    def compose_dispatch(_cfg):
        assert open_scopes == []
        open_scopes.append("dispatch")
        trace.append("enter:dispatch")
        try:
            uc = Mock()
            uc.execute.return_value = True
            yield uc
        finally:
            open_scopes.remove("dispatch")
            trace.append("exit:dispatch")

    def fake_sleep(seconds: float) -> None:
        assert open_scopes == []
        trace.append(f"sleep:{seconds}")

    summary = watch_controller.run_watch_loop(
        ci_config=ci_cfg,
        dispatch_config=dispatch_cfg,
        watch_config=WatchLoopConfig(interval_seconds=5.0, max_ticks=2),
        compose_ci=compose_ci,
        compose_review=compose_review,
        compose_dispatch=compose_dispatch,
        sleep=fake_sleep,
    )

    assert summary.ticks_completed == 2
    assert open_scopes == []
    assert trace == [
        "enter:ci",
        "exit:ci",
        "enter:review",
        "exit:review",
        "enter:dispatch",
        "exit:dispatch",
        "sleep:5.0",
        "enter:ci",
        "exit:ci",
        "enter:review",
        "exit:review",
        "enter:dispatch",
        "exit:dispatch",
    ]


@pytest.mark.parametrize(
    ("status", "released", "expected_text"),
    [
        ("PRE_PUBLISH_BLOCKED", True, "slot released"),
        ("BLOCKED", False, "slot retained"),
    ],
)
def test_watch_warns_when_dispatch_blocks_and_continues(
    status, released, expected_text, caplog
):
    error = RuntimeError("worker failed")
    error.dispatch_blocked_notice = DispatchBlockedNotice(
        task_id="T-1",
        dispatch_id="dispatch-1",
        status=status,
        slot_released=released,
    )
    dispatch = Mock()
    dispatch.execute.side_effect = [error, True]
    dispatch.list_blocked_dispatches.return_value = ()
    ci = Mock()
    ci.execute.return_value = ()
    review = Mock()
    review.execute.return_value = RunReviewPassOutput(reviewed=False)

    summary = watch_controller.run_watch_loop(
        ci_config=_resolved_settings(with_worker=False),
        dispatch_config=_resolved_settings(with_worker=True),
        watch_config=WatchLoopConfig(max_ticks=2),
        compose_ci=lambda _: nullcontext(ci),
        compose_review=lambda _: nullcontext(review),
        compose_dispatch=lambda _: nullcontext(dispatch),
        sleep=lambda _: None,
    )

    assert summary.ticks_completed == 2
    assert not summary.ticks[0].dispatched
    assert summary.ticks[1].dispatched
    assert f"BLOCKED task=T-1 dispatch=dispatch-1 status={status}" in caplog.text
    assert expected_text in caplog.text


def test_watch_warns_on_existing_blocked_dispatches_without_secrets(caplog):
    dispatch = Mock()
    dispatch.execute.return_value = False
    dispatch.list_blocked_dispatches.return_value = (
        BlockedDispatchSummary(
            dispatch_id="disp-pre",
            task_id="T-PRE",
            status="PRE_PUBLISH_BLOCKED",
            slot=None,
        ),
        BlockedDispatchSummary(
            dispatch_id="disp-blk",
            task_id="T-BLK",
            status="BLOCKED",
            slot=1,
        ),
    )
    ci = Mock()
    ci.execute.return_value = ()
    review = Mock()
    review.execute.return_value = RunReviewPassOutput(reviewed=False)

    summary = watch_controller.run_watch_loop(
        ci_config=_resolved_settings(with_worker=False),
        dispatch_config=_resolved_settings(with_worker=True),
        watch_config=WatchLoopConfig(max_ticks=2),
        compose_ci=lambda _: nullcontext(ci),
        compose_review=lambda _: nullcontext(review),
        compose_dispatch=lambda _: nullcontext(dispatch),
        sleep=lambda _: None,
    )

    assert summary.ticks_completed == 2
    assert (
        "BLOCKED task=T-PRE dispatch=disp-pre status=PRE_PUBLISH_BLOCKED: slot released"
        in caplog.text
    )
    assert (
        "BLOCKED task=T-BLK dispatch=disp-blk status=BLOCKED: slot retained"
        in caplog.text
    )
    assert caplog.text.count("dispatch=disp-pre") == 1
    assert caplog.text.count("dispatch=disp-blk") == 1


def test_controller_cli_watch_routes_and_rejects_invalid_flags(monkeypatch, tmp_path):
    cfg_file = tmp_path / "controller.yaml"
    cfg_file.write_text("version: 1\n", encoding="utf-8")

    # Reject --interval with non-watch mode.
    monkeypatch.setattr(
        sys, "argv", ["controller", str(cfg_file), "--once", "--interval", "5"]
    )
    with pytest.raises(SystemExit) as exc:
        controller_cli.run_controller_cli(
            compose_ci=Mock(),
            compose_dispatch=Mock(),
            compose_review=Mock(),
            log_scope=nullcontext,
        )
    assert exc.value.code == 2

    # Reject --watch combined with --once (mutually exclusive).
    monkeypatch.setattr(sys, "argv", ["controller", str(cfg_file), "--watch", "--once"])
    with pytest.raises(SystemExit) as exc:
        controller_cli.run_controller_cli(
            compose_ci=Mock(),
            compose_dispatch=Mock(),
            compose_review=Mock(),
            log_scope=nullcontext,
        )
    assert exc.value.code == 2

    # Fail closed on invalid --interval before touching prepare/compose.
    monkeypatch.setenv("PG_RUNTIME_DSN", DSN)
    prepare_called = Mock()
    monkeypatch.setattr(controller_cli, "read_controller_config", prepare_called)
    monkeypatch.setattr(
        sys, "argv", ["controller", str(cfg_file), "--watch", "--interval", "0"]
    )
    with pytest.raises(SystemExit) as exc:
        controller_cli.run_controller_cli(
            compose_ci=Mock(),
            compose_dispatch=Mock(),
            compose_review=Mock(),
            log_scope=nullcontext,
        )
    assert exc.value.code == 2
    prepare_called.assert_not_called()

    # Valid --watch invokes watch_controller.run_watch_command with parsed args.
    captured: dict[str, object] = {}

    def fake_watch_command(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(watch_controller, "run_watch_command", fake_watch_command)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "controller",
            str(cfg_file),
            "--watch",
            "--interval",
            "3.5",
            "--max-ticks",
            "4",
        ],
    )
    controller_cli.run_controller_cli(
        compose_ci=Mock(),
        compose_dispatch=Mock(),
        compose_review=Mock(),
        log_scope=nullcontext,
    )
    assert captured["interval_seconds"] == 3.5
    assert captured["max_ticks"] == 4


def test_watch_command_fails_closed_when_config_invalid_before_loop(monkeypatch):
    monkeypatch.setenv("PG_RUNTIME_DSN", DSN)
    compose_ci = Mock()
    compose_review = Mock()
    compose_dispatch = Mock()

    with pytest.raises(SystemExit) as exc:
        watch_controller.run_watch_command(
            interval_seconds=10.0,
            max_ticks=1,
            prepare_ci=lambda: _resolved_settings(with_worker=False),
            prepare_dispatch=lambda: (_ for _ in ()).throw(ValueError("bad yaml")),
            compose_ci=compose_ci,
            compose_review=compose_review,
            compose_dispatch=compose_dispatch,
            log_scope=nullcontext,
            sleep=lambda _s: None,
        )

    assert exc.value.code == 2
    compose_ci.assert_not_called()
    compose_review.assert_not_called()
    compose_dispatch.assert_not_called()
