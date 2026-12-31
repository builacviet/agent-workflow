"""Layer: Interfaces/CLI
Responsibility: Validate unified Controller watch settings and run short-scoped CI, Review, and Dispatch ticks.
Dependencies: Application watch loop use case, CLI step adapters, canonical resolved settings, and logging.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from typing import NoReturn

from agent_workflow.app_config import (
    ResolvedControllerSettings,
    WorkerTaskSettings,
    validate_pg_runtime_dsn,
)
from agent_workflow.application.controller.run_watch_loop import (
    RunControllerWatchUseCase,
    WatchLoopConfig,
    WatchLoopSummary,
)
from agent_workflow.application.dispatch.ports import BlockedDispatchSummary
from agent_workflow.application.dispatch.run_dispatch_pass import (
    DispatchBlockedNotice,
    RunDispatchPassUseCase,
)
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.interfaces.cli import (
    ci_controller,
    dispatch_controller,
    review_controller,
)
from agent_workflow.observability.correlation import correlation_scope
from agent_workflow.observability.log_context import log_context
from agent_workflow.observability.structured_logging import dual_sink_log_scope

_LOGGER = logging.getLogger("agent_workflow.interfaces.cli.watch_controller")
sleep = time.sleep


def _validate_watch_settings(
    ci_config: ResolvedControllerSettings,
    dispatch_config: ResolvedControllerSettings,
) -> None:
    """Fail-closed startup validation before entering the watch loop."""
    if not isinstance(ci_config, ResolvedControllerSettings):
        raise InvalidApplicationRequestError("typed CI settings required")
    if (
        not isinstance(dispatch_config, ResolvedControllerSettings)
        or dispatch_config.worker is None
    ):
        raise InvalidApplicationRequestError("typed dispatch settings required")
    validate_pg_runtime_dsn(ci_config.app_config.pg_runtime_dsn)
    validate_pg_runtime_dsn(dispatch_config.app_config.pg_runtime_dsn)
    worker = dispatch_config.worker
    if not isinstance(worker.tasks, Mapping):
        raise InvalidApplicationRequestError("explicit task mapping required")
    if worker.tasks:
        if any(
            not isinstance(key, str)
            or not key.strip()
            or not isinstance(task, WorkerTaskSettings)
            for key, task in worker.tasks.items()
        ):
            raise InvalidApplicationRequestError("explicit task mapping required")
    elif not (isinstance(worker.worktrees_root, str) and worker.worktrees_root.strip()):
        raise InvalidApplicationRequestError(
            "explicit task mapping or worktrees_root required"
        )
    if (
        type(worker.timeout_seconds) is not int
        or not 60 <= worker.timeout_seconds <= 3600
    ):
        raise InvalidApplicationRequestError("invalid dispatch timeout")


def _log_blocked_warning(
    *,
    task_id: str,
    dispatch_id: str,
    status: str,
    slot_released: bool,
) -> None:
    _LOGGER.warning(
        "BLOCKED task=%s dispatch=%s status=%s: %s",
        task_id,
        dispatch_id,
        status,
        "slot released; task remains blocked until reopened"
        if slot_released
        else "slot retained; operator reconciliation required",
    )


def run_watch_loop(
    *,
    ci_config: ResolvedControllerSettings,
    dispatch_config: ResolvedControllerSettings,
    watch_config: WatchLoopConfig,
    compose_ci: ci_controller.ComposeCi,
    compose_review: review_controller.ComposeReview,
    compose_dispatch: dispatch_controller.ComposeDispatch,
    sleep: Callable[[float], None] = sleep,
) -> WatchLoopSummary:
    """Run the unified watch loop with short-scoped composition per step."""
    _validate_watch_settings(ci_config, dispatch_config)
    if type(watch_config) is not WatchLoopConfig:
        raise InvalidApplicationRequestError("WatchLoopConfig is required")

    ci_startup = True
    warned_dispatch_ids: set[str] = set()

    def ci_tick() -> bool:
        nonlocal ci_startup
        is_startup = ci_startup
        with log_context(phase="ci"), compose_ci(ci_config) as use_case:
            result = ci_controller.run_ci_pass(
                use_case, ci_controller.CiRunRequest(startup=is_startup)
            )
        ci_startup = False
        return result.observed_count > 0

    def review_tick() -> bool:
        with log_context(phase="review"):
            result = review_controller.run_review_pass(
                ci_config, compose=compose_review
            )
        return result.reviewed

    def dispatch_tick() -> bool:
        blocked_items: tuple[BlockedDispatchSummary, ...] = ()

        @contextmanager
        def observing_compose(
            cfg: ResolvedControllerSettings,
        ) -> Iterator[RunDispatchPassUseCase]:
            nonlocal blocked_items
            with compose_dispatch(cfg) as use_case:
                recover_orphans = getattr(use_case, "recover_orphan_dispatches", None)
                if callable(recover_orphans):
                    try:
                        recovered_count = recover_orphans()
                        if recovered_count:
                            _LOGGER.warning(
                                "orphan_dispatches_recovered count=%s",
                                recovered_count,
                            )
                    except Exception as recovery_exc:
                        _LOGGER.warning(
                            "Orphan dispatch recovery failed (%s)",
                            type(recovery_exc).__name__,
                        )
                try:
                    yield use_case
                finally:
                    list_blocked = getattr(use_case, "list_blocked_dispatches", None)
                    if callable(list_blocked):
                        task_ids = (
                            set(cfg.worker.tasks)
                            if cfg.worker is not None and cfg.worker.tasks
                            else None
                        )
                        try:
                            found = list_blocked(task_ids)
                            if isinstance(found, (tuple, list)):
                                blocked_items = tuple(
                                    item
                                    for item in found
                                    if isinstance(item, BlockedDispatchSummary)
                                )
                        except Exception as list_exc:
                            _LOGGER.warning(
                                "Failed to query blocked dispatches (%s)",
                                type(list_exc).__name__,
                            )

        def emit_blocked_items() -> None:
            for item in blocked_items:
                if item.dispatch_id not in warned_dispatch_ids:
                    warned_dispatch_ids.add(item.dispatch_id)
                    _log_blocked_warning(
                        task_id=item.task_id,
                        dispatch_id=item.dispatch_id,
                        status=item.status,
                        slot_released=item.slot is None,
                    )

        with log_context(phase="dispatch"):
            try:
                result = dispatch_controller.run_dispatch_pass(
                    dispatch_config, compose=observing_compose
                )
            except Exception as exc:
                notice = getattr(exc, "dispatch_blocked_notice", None)
                if isinstance(notice, DispatchBlockedNotice):
                    if notice.dispatch_id not in warned_dispatch_ids:
                        warned_dispatch_ids.add(notice.dispatch_id)
                        _log_blocked_warning(
                            task_id=notice.task_id,
                            dispatch_id=notice.dispatch_id,
                            status=notice.status,
                            slot_released=notice.slot_released,
                        )
                emit_blocked_items()
                raise
            emit_blocked_items()
            return result.worker_completed

    use_case = RunControllerWatchUseCase(
        ci_tick=ci_tick,
        review_tick=review_tick,
        dispatch_tick=dispatch_tick,
        sleep=sleep,
    )
    return use_case.execute(watch_config)


def run_watch_command(
    *,
    interval_seconds: float,
    max_ticks: int | None,
    prepare_ci: Callable[[], ResolvedControllerSettings],
    prepare_dispatch: Callable[[], ResolvedControllerSettings],
    compose_ci: ci_controller.ComposeCi,
    compose_review: review_controller.ComposeReview,
    compose_dispatch: dispatch_controller.ComposeDispatch,
    log_scope: Callable[[], AbstractContextManager[None]],
    sleep: Callable[[float], None] = sleep,
) -> WatchLoopSummary:
    """Validate watch CLI options and configs fail-closed, then execute the loop."""
    with correlation_scope(correlation_id=os.environ.get("CORRELATION_ID")):
        with log_scope():
            try:
                watch_config = WatchLoopConfig(
                    interval_seconds=interval_seconds,
                    max_ticks=max_ticks,
                )
            except (ValueError, TypeError):
                _finish_error(
                    "invalid_request",
                    "Watch options are invalid. Use a positive --interval and --max-ticks >= 1.",
                    2,
                )

            if "PG_RUNTIME_DSN" not in os.environ:
                _finish_error(
                    "invalid_configuration",
                    "PG_RUNTIME_DSN is required for Controller watch mode.",
                    2,
                )

            try:
                ci_config = prepare_ci()
                dispatch_config = prepare_dispatch()
                _validate_watch_settings(ci_config, dispatch_config)
            except (OSError, UnicodeError, ValueError, TypeError):
                _finish_error(
                    "invalid_configuration",
                    "Controller watch configuration is invalid or unavailable. "
                    "Check PG_RUNTIME_DSN and the controller YAML configuration.",
                    2,
                )
            except InvalidApplicationRequestError:
                _finish_error(
                    "invalid_configuration",
                    "Invalid PostgreSQL Controller watch configuration.",
                    2,
                )

            scratch_dir = (
                dispatch_config.worker.scratch
                if dispatch_config.worker is not None
                else None
            )
            with (
                log_context(service="controller"),
                dual_sink_log_scope(scratch_dir=scratch_dir),
            ):
                summary = run_watch_loop(
                    ci_config=ci_config,
                    dispatch_config=dispatch_config,
                    watch_config=watch_config,
                    compose_ci=compose_ci,
                    compose_review=compose_review,
                    compose_dispatch=compose_dispatch,
                    sleep=sleep,
                )

            if summary.stopped_by_interrupt:
                print(
                    f"Controller watch interrupted; completed {summary.ticks_completed} ticks.",
                    flush=True,
                )
            else:
                print(
                    f"Controller watch finished: {summary.ticks_completed} ticks completed.",
                    flush=True,
                )
            return summary


def _finish_error(reason: str, message: str, exit_code: int) -> NoReturn:
    _LOGGER.error("watch_cli_failure", extra={"reason": reason})
    print(message, file=sys.stderr, flush=True)
    raise SystemExit(exit_code)
