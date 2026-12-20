"""Unit tests for ContextVar-based structured log_context."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from agent_workflow.observability.log_context import (
    LogContext,
    get_log_context,
    log_context,
    set_log_context,
)


def test_log_context_nesting_inherits_and_restores_on_exception():
    assert get_log_context() == LogContext()

    with log_context(service="controller", runtime="codex"):
        assert get_log_context() == LogContext(service="controller", runtime="codex")

        with log_context(
            task_id="SH-06-1", dispatch_id="disp-1", phase="dispatch", round=0
        ):
            assert get_log_context() == LogContext(
                service="controller",
                task_id="SH-06-1",
                dispatch_id="disp-1",
                phase="dispatch",
                round=0,
                runtime="codex",
            )
            with pytest.raises(RuntimeError), log_context(phase="review", task_id=None):
                assert get_log_context() == LogContext(
                    service="controller",
                    task_id=None,
                    dispatch_id="disp-1",
                    phase="review",
                    round=0,
                    runtime="codex",
                )
                raise RuntimeError("boom")

            assert get_log_context() == LogContext(
                service="controller",
                task_id="SH-06-1",
                dispatch_id="disp-1",
                phase="dispatch",
                round=0,
                runtime="codex",
            )

        assert get_log_context() == LogContext(service="controller", runtime="codex")

    assert get_log_context() == LogContext()


def test_log_context_rejects_invalid_types_and_preserves_state():
    with log_context(service="mcp"):
        with pytest.raises(TypeError):
            with log_context(round="not-an-int"):  # type: ignore[arg-type]
                pass
        with pytest.raises(TypeError):
            with log_context(task_id=123):  # type: ignore[arg-type]
                pass
        with pytest.raises(TypeError):
            set_log_context("invalid")  # type: ignore[arg-type]
        assert get_log_context() == LogContext(service="mcp")


def test_log_context_is_isolated_across_threads():
    barrier = Barrier(2)

    def worker(task_id: str) -> LogContext:
        assert get_log_context() == LogContext()
        with log_context(service="controller", task_id=task_id):
            barrier.wait(timeout=5)
            assert get_log_context().task_id == task_id
        return get_log_context()

    with (
        log_context(service="parent", task_id="parent-task"),
        ThreadPoolExecutor(2) as pool,
    ):
        first = pool.submit(worker, "task-a")
        second = pool.submit(worker, "task-b")
        assert first.result(timeout=5) == LogContext()
        assert second.result(timeout=5) == LogContext()
        assert get_log_context() == LogContext(service="parent", task_id="parent-task")


def test_log_context_is_isolated_across_async_tasks():
    async def observe(task_id: str) -> None:
        assert get_log_context().task_id == "root"
        with log_context(task_id=task_id):
            await asyncio.sleep(0)
            assert get_log_context().task_id == task_id
        assert get_log_context().task_id == "root"

    async def main() -> None:
        with log_context(service="webhook", task_id="root"):
            await asyncio.gather(observe("t-1"), observe("t-2"))
            assert get_log_context() == LogContext(service="webhook", task_id="root")

    asyncio.run(main())
    assert get_log_context() == LogContext()
