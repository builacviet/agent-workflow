"""Pure Application unit tests for RunControllerWatchUseCase."""

from __future__ import annotations

import logging

import pytest

from agent_workflow.application.controller.run_watch_loop import (
    RunControllerWatchUseCase,
    WatchLoopConfig,
)
from agent_workflow.application.exceptions import InvalidApplicationRequestError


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


def test_watch_loop_rejects_non_callable_or_invalid_config():
    with pytest.raises(InvalidApplicationRequestError):
        RunControllerWatchUseCase(
            ci_tick="not-callable",  # type: ignore[arg-type]
            review_tick=lambda: False,
            dispatch_tick=lambda: False,
        )
    uc = RunControllerWatchUseCase(
        ci_tick=lambda: False,
        review_tick=lambda: False,
        dispatch_tick=lambda: False,
        sleep=lambda _s: None,
    )
    with pytest.raises(InvalidApplicationRequestError):
        uc.execute("invalid-config")  # type: ignore[arg-type]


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


def test_watch_loop_logs_step_error_type_and_sanitized_single_line_message(caplog):
    caplog.set_level(logging.WARNING)
    raw_msg = (
        "db failed\n"
        "dsn=postgresql://user:supersecret@db.internal:5432/app\n"
        "Authorization: Bearer abcdef123456\n"
        "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQE\n-----END PRIVATE KEY-----\n"
        + ("x" * 300)
    )

    uc = RunControllerWatchUseCase(
        ci_tick=lambda: (_ for _ in ()).throw(RuntimeError(raw_msg)),
        review_tick=lambda: True,
        dispatch_tick=lambda: True,
        sleep=lambda _s: None,
    )
    summary = uc.execute(WatchLoopConfig(interval_seconds=1.0, max_ticks=1))

    assert summary.ticks_completed == 1
    warning_messages = [
        rec.getMessage()
        for rec in caplog.records
        if rec.levelno == logging.WARNING
        and "watch_tick_step_failed" in rec.getMessage()
    ]
    assert len(warning_messages) == 1
    msg = warning_messages[0]
    assert "step=ci" in msg
    assert "error_type=RuntimeError" in msg
    assert "error=" in msg
    assert "\n" not in msg
    assert "supersecret" not in msg
    assert "abcdef123456" not in msg
    assert "MIIEvQIBADANBgkqhkiG9w0BAQE" not in msg
    assert len(msg) < 320


def test_watch_loop_persists_sanitized_container_output_excerpt(caplog):
    caplog.set_level(logging.WARNING)
    secret_token = "sk-very-secret-openai-token-999"

    def fail_with_excerpt() -> bool:
        err = RuntimeError("invalid Codex receipt: Expecting value (raw_bytes=628)")
        setattr(
            err,
            "container_output_excerpt",
            f"Codex exited early\ntoken={secret_token}\nrate limit reached",
        )
        raise err

    uc = RunControllerWatchUseCase(
        ci_tick=lambda: True,
        review_tick=lambda: True,
        dispatch_tick=fail_with_excerpt,
        sleep=lambda _s: None,
    )
    summary = uc.execute(WatchLoopConfig(interval_seconds=1.0, max_ticks=1))

    assert summary.ticks_completed == 1
    records = [
        rec for rec in caplog.records if "watch_tick_step_failed" in rec.getMessage()
    ]
    assert len(records) == 1
    rec = records[0]
    stderr_tail = getattr(rec, "stderr_tail", None)
    assert isinstance(stderr_tail, str)
    assert "Codex exited early" in stderr_tail
    assert "rate limit reached" in stderr_tail
    assert secret_token not in stderr_tail
    assert secret_token not in rec.getMessage()
    assert f"stderr_tail={stderr_tail}" in rec.getMessage()


def test_watch_loop_falls_back_to_container_stderr_tail(caplog):
    caplog.set_level(logging.WARNING)

    def fail_with_stderr() -> bool:
        err = RuntimeError("stage failed")
        setattr(err, "container_stderr_tail", "fatal: unexpected exit")
        raise err

    uc = RunControllerWatchUseCase(
        ci_tick=lambda: True,
        review_tick=lambda: True,
        dispatch_tick=fail_with_stderr,
        sleep=lambda _s: None,
    )
    uc.execute(WatchLoopConfig(interval_seconds=1.0, max_ticks=1))

    records = [
        rec for rec in caplog.records if "watch_tick_step_failed" in rec.getMessage()
    ]
    assert len(records) == 1
    assert getattr(records[0], "stderr_tail", None) == "fatal: unexpected exit"
