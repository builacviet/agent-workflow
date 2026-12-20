"""Layer: Interfaces/CLI
Responsibility: Present a single typed PostgreSQL Review pass request and response.
Dependencies: Application Review pass use case and canonical resolved settings.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import NoReturn

from agent_workflow.app_config import (
    ResolvedControllerSettings,
    validate_pg_runtime_dsn,
)
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.review.use_cases.run_review_pass import (
    RunReviewPassInput,
    RunReviewPassOutput,
    RunReviewPassUseCase,
)
from agent_workflow.observability.redaction import sanitize_log_text

_LOGGER = logging.getLogger(__name__)

ComposeReview = Callable[
    [ResolvedControllerSettings], AbstractContextManager[RunReviewPassUseCase]
]


@dataclass(frozen=True, slots=True)
class ReviewRunResponse:
    reviewed: bool
    task_id: str | None = None
    verdict: str | None = None


def run_review_pass(
    config: ResolvedControllerSettings,
    *,
    compose: ComposeReview,
    task_id: str | None = None,
) -> ReviewRunResponse:
    """Validate typed settings and execute one autonomous review pass."""
    if not isinstance(config, ResolvedControllerSettings):
        raise InvalidApplicationRequestError("typed controller settings required")
    validate_pg_runtime_dsn(config.app_config.pg_runtime_dsn)
    with compose(config) as use_case:
        result: RunReviewPassOutput = use_case.execute(
            RunReviewPassInput(task_id=task_id)
        )
    return ReviewRunResponse(
        reviewed=result.reviewed,
        task_id=result.task_id,
        verdict=result.verdict,
    )


def run_review_command(
    *,
    prepare: Callable[[], ResolvedControllerSettings],
    compose: ComposeReview,
) -> None:
    """Translate terminal failures and report only after the factory closes."""
    try:
        try:
            config = prepare()
        except (OSError, ValueError, TypeError) as exc:
            _LOGGER.error(
                "review_cli_config_failed phase=review error_type=%s detail=%s",
                type(exc).__name__,
                sanitize_log_text(str(exc), max_length=300),
                extra={
                    "event": "review_cli_failure",
                    "phase": "review",
                    "error_type": type(exc).__name__,
                },
            )
            _finish_error(
                "PostgreSQL review configuration is invalid or unavailable. "
                "Check PG_RUNTIME_DSN and the controller configuration."
            )
        result = run_review_pass(config, compose=compose)
    except InvalidApplicationRequestError as exc:
        _LOGGER.error(
            "review_cli_request_rejected phase=review error_type=%s detail=%s",
            type(exc).__name__,
            sanitize_log_text(str(exc), max_length=300),
            extra={
                "event": "review_cli_failure",
                "phase": "review",
                "error_type": type(exc).__name__,
            },
        )
        _finish_error("Invalid PostgreSQL review configuration.")
    except KeyboardInterrupt:
        _finish_error("PostgreSQL review interrupted.", exit_code=130)
    except Exception as exc:
        _LOGGER.error(
            "review_cli_failed phase=review error_type=%s detail=%s",
            type(exc).__name__,
            sanitize_log_text(str(exc), max_length=300),
            extra={
                "event": "review_cli_failure",
                "phase": "review",
                "error_type": type(exc).__name__,
            },
        )
        _finish_error(
            "PostgreSQL review failed. Inspect review queue and claim state "
            "before retrying."
        )

    if result.reviewed:
        print(
            f"PostgreSQL review: completed {result.task_id} ({result.verdict}).",
            flush=True,
        )
    else:
        print("PostgreSQL review: no reviewable task claimed.", flush=True)


def _finish_error(message: str, *, exit_code: int = 1) -> NoReturn:
    print(message, file=sys.stderr, flush=True)
    raise SystemExit(exit_code)
