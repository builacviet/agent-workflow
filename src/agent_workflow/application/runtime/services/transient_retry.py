"""Layer: Application
Responsibility: Retry explicitly classified transient phase failures within dispatch bounds.
Dependencies: Application/domain errors, logging and an injected sleep operation.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from typing import TypeVar

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.contracts.exceptions import BusinessRuleError

_T = TypeVar("_T")
_TRANSIENT_HTTP_STATUSES = frozenset({429, 502, 503, 504})
_TRANSIENT_NETWORK_SUBSTRINGS = (
    "fetch failed",
    "econnreset",
    "connection reset",
    "503 server unavailable",
    "502 bad gateway",
    "504 gateway timeout",
)
_NON_TRANSIENT_SUBSTRINGS = (
    "model_not_found",
    "invalid_request_error",
    "invalid request",
    "permission denied",
    "unauthorized",
    "forbidden",
)
_logger = logging.getLogger(__name__)


def is_transient_infra_error(exc: BaseException) -> bool:
    """Return true only for the narrow, explicitly supported transient whitelist."""
    if isinstance(exc, BusinessRuleError):
        return False
    message = str(exc).lower()
    if "invalid codex receipt: expecting value" in message:
        return True
    if isinstance(exc, RuntimeContractError):
        return False
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    for cls in type(exc).__mro__:
        if cls.__name__ == "TransportError" and cls.__module__.startswith("httpx"):
            return True
    status = getattr(exc, "status_code", getattr(exc, "response_status", None))
    if type(status) is int and status in _TRANSIENT_HTTP_STATUSES:
        return True
    if any(token in message for token in _NON_TRANSIENT_SUBSTRINGS):
        return False
    if any(token in message for token in _TRANSIENT_NETWORK_SUBSTRINGS):
        return True
    return False


def run_with_transient_retry(
    operation: Callable[[], _T],
    *,
    phase: str,
    delays_s: Sequence[float],
    require_leadership: Callable[[], None],
    check_budget: Callable[[], None],
    sleep: Callable[[float], None] = time.sleep,
    retryable: Callable[[BaseException], bool] = is_transient_infra_error,
) -> _T:
    """Run an operation with bounded retries, checking fences before every retry."""
    if not isinstance(phase, str) or not phase.strip():
        raise ValueError("phase must be nonempty")
    if any(type(delay) not in (int, float) or delay < 0 for delay in delays_s):
        raise ValueError("retry delays must be non-negative numbers")
    attempt = 1
    while True:
        try:
            return operation()
        except Exception as exc:
            if attempt > len(delays_s) or not retryable(exc):
                raise
            delay = float(delays_s[attempt - 1])
            require_leadership()
            check_budget()
            _logger.warning(
                "phase_transient_retry",
                extra={
                    "phase": phase,
                    "attempt": attempt,
                    "delay_s": delay,
                    "error_type": type(exc).__name__,
                },
            )
            sleep(delay)
            attempt += 1
