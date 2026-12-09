"""Layer: Interfaces/CLI
Responsibility: Validate Controller CLI input and route each supported mode.
Dependencies: Shared config reader, CI and Dispatch adapters, and injected providers.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import AbstractContextManager
from enum import Enum, auto
from pathlib import Path
from typing import NoReturn

from agent_workflow.app_config import ResolvedControllerSettings
from agent_workflow.interfaces.cli import (
    ci_controller,
    dispatch_controller,
    review_controller,
    watch_controller,
)
from agent_workflow.interfaces.cli.controller_config import read_controller_config


class _Mode(Enum):
    DISPATCH = auto()
    CI_ONCE = auto()
    CI_WATCH = auto()
    REVIEW_ONCE = auto()
    WATCH = auto()


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse's default message can echo arbitrary argument values.
        super().error("Provide a config path and exactly one supported mode.")


def run_controller_cli(
    *,
    compose_ci: ci_controller.ComposeCi,
    compose_dispatch: dispatch_controller.ComposeDispatch,
    log_scope: Callable[[], AbstractContextManager[None]],
    compose_review: review_controller.ComposeReview | None = None,
) -> None:
    parser = _ArgumentParser(
        description="Run PostgreSQL dispatch, review, or reconcile CI.",
        allow_abbrev=False,
    )
    parser.add_argument("config", type=Path)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument(
        "--once",
        dest="mode",
        action="store_const",
        const=_Mode.DISPATCH,
        help="run one dispatch pass",
    )
    modes.add_argument(
        "--ci-once",
        dest="mode",
        action="store_const",
        const=_Mode.CI_ONCE,
        help="reconcile CI once without dispatching agents",
    )
    modes.add_argument(
        "--ci-watch",
        dest="mode",
        action="store_const",
        const=_Mode.CI_WATCH,
        help="consume the CI inbox without dispatching agents",
    )
    modes.add_argument(
        "--review-once",
        dest="mode",
        action="store_const",
        const=_Mode.REVIEW_ONCE,
        help="run one autonomous TL review pass",
    )
    modes.add_argument(
        "--watch",
        dest="mode",
        action="store_const",
        const=_Mode.WATCH,
        help="run unified CI, review, and dispatch watch loop",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=None,
        help="watch loop interval in seconds (default: 15.0; only valid with --watch)",
    )
    parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="optional maximum watch ticks before stopping (only valid with --watch)",
    )
    args = parser.parse_args()
    mode: _Mode = args.mode
    config_path: Path = args.config
    if mode is not _Mode.WATCH and (
        args.interval is not None or args.max_ticks is not None
    ):
        parser.error("--interval and --max-ticks are only valid with --watch")

    def prepare() -> ResolvedControllerSettings:
        return read_controller_config(
            config_path, mode="dispatch" if mode is _Mode.DISPATCH else "ci"
        )

    if mode is _Mode.WATCH:
        if compose_review is None:
            raise ValueError("review composition provider is required")
        watch_controller.run_watch_command(
            interval_seconds=15.0 if args.interval is None else args.interval,
            max_ticks=args.max_ticks,
            prepare_ci=lambda: read_controller_config(config_path, mode="ci"),
            prepare_dispatch=lambda: read_controller_config(
                config_path, mode="dispatch"
            ),
            compose_ci=compose_ci,
            compose_review=compose_review,
            compose_dispatch=compose_dispatch,
            log_scope=log_scope,
        )
        return

    if mode is _Mode.DISPATCH:
        dispatch_controller.run_dispatch_command(
            once=True,
            acknowledge=None,
            reconciled=False,
            prepare=prepare,
            compose=compose_dispatch,
        )
        return

    if mode is _Mode.REVIEW_ONCE:
        if compose_review is None:
            raise ValueError("review composition provider is required")
        review_controller.run_review_command(
            prepare=prepare,
            compose=compose_review,
        )
        return

    ci_controller.run_ci_command(
        ci_once=mode is _Mode.CI_ONCE,
        ci_watch=mode is _Mode.CI_WATCH,
        dispatch_once=False,
        acknowledge=None,
        reconciled=False,
        prepare=prepare,
        compose=compose_ci,
        log_scope=log_scope,
    )
