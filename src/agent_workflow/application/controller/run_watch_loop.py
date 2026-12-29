"""Layer: Application
Responsibility: Orchestrate the unified Controller watch loop (CI -> Review -> Dispatch).
Dependencies: Standard library and Application exceptions only.
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from agent_workflow.application.exceptions import InvalidApplicationRequestError

_LOGGER = logging.getLogger("agent_workflow.application.controller.run_watch_loop")

_MAX_ERROR_MESSAGE_LENGTH = 240
_MAX_STDERR_TAIL_LENGTH = 500
_PEM_PATTERN = re.compile(
    r"-----BEGIN [^-]+-----.*?(?:-----END [^-]+-----|$)",
    re.IGNORECASE,
)
_DSN_CREDENTIAL_PATTERN = re.compile(
    r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:@]+):([^@\s]+)@"
)
_AUTH_SCHEME_PATTERN = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/]+=*")
_TOKEN_PREFIX_PATTERN = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]+|xox[baprs]-[A-Za-z0-9-]+|AIza[0-9A-Za-z_-]+)\b"
)
_KV_SECRET_PATTERN = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)\s*([:=])\s*([^\s,;]+)"
)


def _sanitize_text(raw: str, *, max_length: int) -> str:
    """Return a bounded, single-line, credential-redacted string."""
    single_line = " ".join(raw.split())
    if not single_line:
        return ""
    sanitized = _PEM_PATTERN.sub("[REDACTED_PEM]", single_line)
    sanitized = _DSN_CREDENTIAL_PATTERN.sub(r"\1[REDACTED]@", sanitized)
    sanitized = _AUTH_SCHEME_PATTERN.sub(r"\1 [REDACTED]", sanitized)
    sanitized = _TOKEN_PREFIX_PATTERN.sub("[REDACTED_TOKEN]", sanitized)
    sanitized = _KV_SECRET_PATTERN.sub(r"\1\2[REDACTED]", sanitized)
    if len(sanitized) > max_length:
        return f"{sanitized[: max_length - 3]}..."
    return sanitized


def _sanitize_error_message(
    exc: Exception, *, max_length: int = _MAX_ERROR_MESSAGE_LENGTH
) -> str:
    """Return a bounded, single-line, credential-redacted error message."""
    return _sanitize_text(str(exc), max_length=max_length) or "(no message)"


def _extract_stderr_tail(exc: Exception) -> str | None:
    """Extract and sanitize optional container output excerpt attached to exc."""
    for attr in ("container_output_excerpt", "container_stderr_tail"):
        raw = getattr(exc, attr, None)
        if isinstance(raw, str) and raw.strip():
            sanitized = _sanitize_text(raw, max_length=_MAX_STDERR_TAIL_LENGTH)
            return sanitized or None
    return None


@dataclass(frozen=True, slots=True)
class WatchLoopConfig:
    """Validated settings for the unified Controller watch loop."""

    interval_seconds: float = 15.0
    max_ticks: int | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.interval_seconds, bool)
            or not isinstance(self.interval_seconds, (int, float))
            or not math.isfinite(self.interval_seconds)
            or self.interval_seconds <= 0
        ):
            raise ValueError("interval_seconds must be a finite positive number")
        if self.max_ticks is not None and (
            type(self.max_ticks) is not int or self.max_ticks < 1
        ):
            raise ValueError("max_ticks must be an integer >= 1 or None")


@dataclass(frozen=True, slots=True)
class WatchTickSummary:
    """Outcome of a single unified watch tick."""

    tick_number: int
    ci_processed: bool
    reviewed: bool
    dispatched: bool
    errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class WatchLoopSummary:
    """Aggregate summary returned when the unified watch loop stops."""

    ticks_completed: int
    stopped_by_interrupt: bool
    ticks: tuple[WatchTickSummary, ...]


class RunControllerWatchUseCase:
    """Run CI reconciliation, TL review, and Coder dispatch in strict order per tick."""

    def __init__(
        self,
        *,
        ci_tick: Callable[[], bool],
        review_tick: Callable[[], bool],
        dispatch_tick: Callable[[], bool],
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not (
            callable(ci_tick)
            and callable(review_tick)
            and callable(dispatch_tick)
            and callable(sleep)
        ):
            raise InvalidApplicationRequestError(
                "ci_tick, review_tick, dispatch_tick, and sleep must be callable"
            )
        self._ci_tick = ci_tick
        self._review_tick = review_tick
        self._dispatch_tick = dispatch_tick
        self._sleep = sleep

    def execute(self, config: WatchLoopConfig | None = None) -> WatchLoopSummary:
        """Execute watch ticks until max_ticks is reached or KeyboardInterrupt arrives."""
        resolved_config = WatchLoopConfig() if config is None else config
        if type(resolved_config) is not WatchLoopConfig:
            raise InvalidApplicationRequestError("WatchLoopConfig is required")

        ticks: list[WatchTickSummary] = []
        stopped_by_interrupt = False
        tick_number = 0

        try:
            while True:
                tick_number += 1
                errors: list[str] = []

                ci_processed = self._run_step(
                    tick_number=tick_number,
                    step_name="ci",
                    step=self._ci_tick,
                    errors=errors,
                )
                reviewed = self._run_step(
                    tick_number=tick_number,
                    step_name="review",
                    step=self._review_tick,
                    errors=errors,
                )
                dispatched = self._run_step(
                    tick_number=tick_number,
                    step_name="dispatch",
                    step=self._dispatch_tick,
                    errors=errors,
                )

                summary = WatchTickSummary(
                    tick_number=tick_number,
                    ci_processed=ci_processed,
                    reviewed=reviewed,
                    dispatched=dispatched,
                    errors=tuple(errors),
                )
                ticks.append(summary)
                _LOGGER.info(
                    "watch_tick_completed",
                    extra={
                        "tick_number": summary.tick_number,
                        "ci_processed": summary.ci_processed,
                        "reviewed": summary.reviewed,
                        "dispatched": summary.dispatched,
                        "error_count": len(summary.errors),
                    },
                )

                if (
                    resolved_config.max_ticks is not None
                    and tick_number >= resolved_config.max_ticks
                ):
                    break

                self._sleep(resolved_config.interval_seconds)
        except KeyboardInterrupt:
            stopped_by_interrupt = True
            _LOGGER.info(
                "watch_loop_interrupted",
                extra={"ticks_completed": len(ticks)},
            )

        return WatchLoopSummary(
            ticks_completed=len(ticks),
            stopped_by_interrupt=stopped_by_interrupt,
            ticks=tuple(ticks),
        )

    @staticmethod
    def _run_step(
        *,
        tick_number: int,
        step_name: str,
        step: Callable[[], bool],
        errors: list[str],
    ) -> bool:
        try:
            return bool(step())
        except Exception as exc:
            error_type = type(exc).__name__
            sanitized_error = _sanitize_error_message(exc)
            stderr_tail = _extract_stderr_tail(exc)
            errors.append(f"{step_name}: {error_type}")
            extra: dict[str, object] = {
                "tick_number": tick_number,
                "step": step_name,
                "error_type": error_type,
            }
            if stderr_tail is not None:
                extra["stderr_tail"] = stderr_tail
                _LOGGER.warning(
                    "watch_tick_step_failed step=%s error_type=%s error=%s stderr_tail=%s",
                    step_name,
                    error_type,
                    sanitized_error,
                    stderr_tail,
                    extra=extra,
                )
            else:
                _LOGGER.warning(
                    "watch_tick_step_failed step=%s error_type=%s error=%s",
                    step_name,
                    error_type,
                    sanitized_error,
                    extra=extra,
                )
            return False
