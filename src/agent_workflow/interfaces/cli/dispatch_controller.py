"""Layer: Interfaces/CLI
Responsibility: Present a single typed PostgreSQL Dispatch request and response.
Dependencies: Application Dispatch use case and canonical resolved settings.
"""

import argparse
import logging
import sys
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import NoReturn

from agent_workflow.app_config import (
    ResolvedControllerSettings,
    WorkerTaskSettings,
    validate_pg_runtime_dsn,
)
from agent_workflow.application.dispatch.run_dispatch_pass import RunDispatchPassUseCase
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.interfaces.cli.controller_config import (
    read_controller_config as read_controller_config,
)
from agent_workflow.observability.redaction import sanitize_log_text

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DispatchRunRequest:
    task_ids: frozenset[str] | None
    timeout_seconds: int


@dataclass(frozen=True, slots=True)
class DispatchRunResponse:
    worker_completed: bool


ComposeDispatch = Callable[
    [ResolvedControllerSettings], AbstractContextManager[RunDispatchPassUseCase]
]


def add_dispatch_argument(parser: argparse.ArgumentParser) -> None:
    """Register the shared one-shot flag for PostgreSQL and legacy callers."""
    parser.add_argument("--once", action="store_true")


def run_dispatch_pass(
    config: ResolvedControllerSettings, *, compose: ComposeDispatch
) -> DispatchRunResponse:
    """Validate typed input and invoke the Application pass in its resource scope."""
    if not isinstance(config, ResolvedControllerSettings) or config.worker is None:
        raise InvalidApplicationRequestError("typed dispatch settings required")
    validate_pg_runtime_dsn(config.app_config.pg_runtime_dsn)
    worker = config.worker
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
        task_ids: frozenset[str] | None = frozenset(worker.tasks)
    elif isinstance(worker.worktrees_root, str) and worker.worktrees_root.strip():
        task_ids = None
    else:
        raise InvalidApplicationRequestError(
            "explicit task mapping or worktrees_root required"
        )
    if (
        type(worker.timeout_seconds) is not int
        or not 60 <= worker.timeout_seconds <= 3600
    ):
        raise InvalidApplicationRequestError("invalid dispatch timeout")
    request = DispatchRunRequest(task_ids, worker.timeout_seconds)

    with compose(config) as use_case:
        completed = use_case.execute(
            None if request.task_ids is None else set(request.task_ids),
            request.timeout_seconds,
        )
    return DispatchRunResponse(worker_completed=completed)


def run_dispatch_command(
    *,
    once: bool,
    acknowledge: str | None,
    reconciled: bool,
    prepare: Callable[[], ResolvedControllerSettings],
    compose: ComposeDispatch,
) -> None:
    """Translate terminal failures and report only after the factory closes."""
    if not once or acknowledge is not None or reconciled:
        _finish_error(
            "PostgreSQL supports only explicit --once, --ci-once or --ci-watch"
        )

    try:
        try:
            config = prepare()
        except (OSError, ValueError, TypeError) as exc:
            _LOGGER.error(
                "dispatch_cli_config_failed phase=dispatch error_type=%s detail=%s",
                type(exc).__name__,
                sanitize_log_text(str(exc), max_length=300),
                extra={
                    "event": "dispatch_cli_failure",
                    "phase": "dispatch",
                    "error_type": type(exc).__name__,
                },
            )
            _finish_error(
                "PostgreSQL dispatch configuration is invalid or unavailable. "
                "Check PG_RUNTIME_DSN and the controller configuration."
            )
        result = run_dispatch_pass(config, compose=compose)
    except InvalidApplicationRequestError as exc:
        _LOGGER.error(
            "dispatch_cli_request_rejected phase=dispatch error_type=%s detail=%s",
            type(exc).__name__,
            sanitize_log_text(str(exc), max_length=300),
            extra={
                "event": "dispatch_cli_failure",
                "phase": "dispatch",
                "error_type": type(exc).__name__,
            },
        )
        _finish_error("Invalid PostgreSQL dispatch Worker configuration.")
    except KeyboardInterrupt:
        _finish_error("PostgreSQL dispatch interrupted.", exit_code=130)
    except Exception as exc:
        _LOGGER.error(
            "dispatch_cli_failed phase=dispatch error_type=%s detail=%s",
            type(exc).__name__,
            sanitize_log_text(str(exc), max_length=300),
            extra={
                "event": "dispatch_cli_failure",
                "phase": "dispatch",
                "error_type": type(exc).__name__,
            },
        )
        _finish_error(
            "PostgreSQL dispatch failed. Inspect leadership and dispatch state "
            "before retrying."
        )

    print(
        "PostgreSQL dispatch: Worker completed."
        if result.worker_completed
        else "PostgreSQL dispatch: no work claimed.",
        flush=True,
    )


def _finish_error(message: str, *, exit_code: int = 1) -> NoReturn:
    print(message, file=sys.stderr, flush=True)
    raise SystemExit(exit_code)
