"""Unit tests for SH-02B-6 AC-01 & AC-02: Unified Controller Watch Loop and CLI --watch."""

from __future__ import annotations

import logging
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
from agent_workflow.application.controller.run_watch_loop import (
    RunControllerWatchUseCase,
    WatchLoopConfig,
)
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


@pytest.mark.parametrize(
    ("interval_seconds", "max_ticks"),
    [
        (0, None),
        (-1.5, None),
        (float("nan"), None),
        (float("inf"), None),
        (True, None),
        (15.0, 0),
        (15.0, -2),
        (15.0, True),
    ],
)
def test_watch_loop_config_rejects_invalid_values(interval_seconds, max_ticks):
    with pytest.raises(ValueError):
        WatchLoopConfig(interval_seconds=interval_seconds, max_ticks=max_ticks)


def test_watch_loop_executes_strict_order_and_respects_max_ticks():
    events: list[str] = []
    sleeps: list[float] = []

    def ci_tick() -> bool:
        events.append("ci")
        return True

    def review_tick() -> bool:
        events.append("review")
        return False

    def dispatch_tick() -> bool:
        events.append("dispatch")
        return True

    uc = RunControllerWatchUseCase(
        ci_tick=ci_tick,
        review_tick=review_tick,
        dispatch_tick=dispatch_tick,
        sleep=sleeps.append,
    )
    summary = uc.execute(WatchLoopConfig(interval_seconds=2.5, max_ticks=2))

    assert summary.ticks_completed == 2
    assert summary.stopped_by_interrupt is False
    assert events == ["ci", "review", "dispatch", "ci", "review", "dispatch"]
    assert sleeps == [2.5]
    assert [t.tick_number for t in summary.ticks] == [1, 2]
    assert all(
        t.ci_processed and not t.reviewed and t.dispatched and t.errors == ()
        for t in summary.ticks
    )


def test_watch_loop_isolates_transient_step_errors_without_leaking_secrets(caplog):
    caplog.set_level(logging.WARNING)
    secret_token = "ghp_super_secret_token_value_12345"
    calls: list[str] = []

    def ci_tick() -> bool:
        calls.append("ci")
        raise RuntimeError(f"upstream failed with token={secret_token}")

    def review_tick() -> bool:
        calls.append("review")
        return True

    def dispatch_tick() -> bool:
        calls.append("dispatch")
        if len(calls) <= 3:
            raise TimeoutError(f"timeout bearing {secret_token}")
        return True

    uc = RunControllerWatchUseCase(
        ci_tick=ci_tick,
        review_tick=review_tick,
        dispatch_tick=dispatch_tick,
        sleep=lambda _s: None,
    )
    summary = uc.execute(WatchLoopConfig(interval_seconds=1.0, max_ticks=2))

    assert summary.ticks_completed == 2
    assert summary.stopped_by_interrupt is False
    assert calls == ["ci", "review", "dispatch", "ci", "review", "dispatch"]

    tick1, tick2 = summary.ticks
    assert tick1.ci_processed is False
    assert tick1.reviewed is True
    assert tick1.dispatched is False
    assert tick1.errors == ("ci: RuntimeError", "dispatch: TimeoutError")

    assert tick2.ci_processed is False
    assert tick2.reviewed is True
    assert tick2.dispatched is True
    assert tick2.errors == ("ci: RuntimeError",)

    assert secret_token not in caplog.text
    for tick in summary.ticks:
        for err in tick.errors:
            assert secret_token not in err


def test_watch_loop_handles_keyboard_interrupt_cleanly():
    def sleep_interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    uc = RunControllerWatchUseCase(
        ci_tick=lambda: True,
        review_tick=lambda: False,
        dispatch_tick=lambda: False,
        sleep=sleep_interrupt,
    )
    summary = uc.execute(WatchLoopConfig(interval_seconds=1.0, max_ticks=None))

    assert summary.ticks_completed == 1
    assert summary.stopped_by_interrupt is True
    assert len(summary.ticks) == 1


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
