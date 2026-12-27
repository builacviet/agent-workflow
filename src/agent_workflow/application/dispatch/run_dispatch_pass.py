"""Layer: Application
Responsibility: Run one dispatch under the Controller leadership fence.
Dependencies: Dispatch ports, execution budget, and Domain rules.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, ParamSpec, TypeVar

from agent_workflow.application.dispatch.eligibility import (
    validate_dispatch_eligibility,
)
from agent_workflow.application.dispatch.ports import (
    BlockedDispatchSummary,
    DispatchClaim,
    IBaseShaResolver,
    ICoderAssignmentReader,
    IDispatchLeadership,
    IDispatchRepository,
)
from agent_workflow.application.exceptions import (
    DispatchCleanupUnconfirmedError,
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.application.notifications import (
    IOwnerNotifier,
    OwnerNotification,
    sanitize_notification_text,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    DispatchAssignment,
)
from agent_workflow.budget import dispatch_budget
from agent_workflow.domain.states import DispatchStatus
from agent_workflow.domain.task.authorization import REPOSITORY
from agent_workflow.observability.redaction import sanitize_log_text

if TYPE_CHECKING:
    from agent_workflow.application.runtime.services.agent_execution import (
        AgentExecutionService,
    )

_P = ParamSpec("_P")
_T = TypeVar("_T")

logger = logging.getLogger(__name__)

_PRE_PUBLISH_STAGES = frozenset({"preflight", "prepare", "code", "test"})


@dataclass(frozen=True, slots=True)
class DispatchBlockedNotice:
    task_id: str
    dispatch_id: str
    status: str
    slot_released: bool = False


_SUMMARY_ALLOWED_EXCEPTIONS = (
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
    DispatchCleanupUnconfirmedError,
)


def _format_block_detail(exc: BaseException) -> str | None:
    try:
        stage = getattr(exc, "dispatch_stage", "unknown")
        if not isinstance(stage, str) or stage not in {
            "preflight",
            "prepare",
            "code",
            "test",
            "publish",
            "finalize",
            "unknown",
        }:
            stage = "unknown"
        result = f"stage={stage} error={type(exc).__name__}"
        if not isinstance(exc, _SUMMARY_ALLOWED_EXCEPTIONS):
            return result
        raw = str(exc)
        raw = re.sub(
            r"(?is)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
            "[REDACTED]",
            raw,
        )
        raw = re.sub(
            r"(?i)\bpostgres(?:ql)?(?:\+[a-z0-9_]+)?://[^\s]+", "[REDACTED]", raw
        )
        raw = re.sub(r"(?i)\bbearer\s+[^\s,;]+", "Bearer [REDACTED]", raw)
        raw = re.sub(
            r"\b(?:sk-[A-Za-z0-9_-]+|AIza[A-Za-z0-9_-]+|ya29\.[A-Za-z0-9._-]+|gh[pousr]_[A-Za-z0-9_]+)",
            "[REDACTED]",
            raw,
        )
        raw = re.sub(
            r"(?i)\b[A-Za-z0-9_-]*(?:api[_-]?key|token|secret|password)\s*[=:]\s*[^\s,;]+",
            "[REDACTED]",
            raw,
        )
        summary = sanitize_notification_text(raw, max_length=280)
        return f"{result}: {summary}" if summary else result
    except BaseException:
        return None


def _is_pre_publish_failure(exc: BaseException, *, worker_started: bool) -> bool:
    if not isinstance(exc, Exception) or isinstance(
        exc, DispatchCleanupUnconfirmedError
    ):
        return False
    stage = getattr(exc, "dispatch_stage", "unknown")
    if not worker_started:
        return stage not in ("publish", "finalize")
    return isinstance(stage, str) and stage in _PRE_PUBLISH_STAGES


def _block_dispatch(
    dispatch: IDispatchRepository,
    dispatch_id: str,
    detail: str | None,
    *,
    pre_publish: bool = False,
) -> None:
    if pre_publish:
        try:
            dispatch.block(dispatch_id, detail, pre_publish=True)
            return
        except TypeError as exc:
            if "unexpected keyword argument" not in str(exc) and "takes" not in str(
                exc
            ):
                raise
    try:
        dispatch.block(dispatch_id, detail)
    except TypeError as exc:
        if "positional argument" not in str(exc) and "takes" not in str(exc):
            raise
        dispatch.block(dispatch_id)


def _fenced(
    guard: Callable[[], None],
    operation: Callable[_P, _T],
    /,
    *args: _P.args,
    **kwargs: _P.kwargs,
) -> _T:
    guard()
    result = operation(*args, **kwargs)
    guard()
    return result


class RunDispatchPassUseCase:
    def __init__(
        self,
        leadership: IDispatchLeadership,
        dispatch: IDispatchRepository,
        assignment: ICoderAssignmentReader[DispatchAssignment],
        agent_execution: AgentExecutionService,
        *,
        owner_notifier: IOwnerNotifier | None = None,
        base_sha_resolver: IBaseShaResolver | None = None,
    ) -> None:
        self._leadership = leadership
        self._dispatch = dispatch
        self._assignment = assignment
        self._agent_execution = agent_execution
        self._owner_notifier = owner_notifier
        self._base_sha_resolver = base_sha_resolver

    def execute(self, task_ids: set[str] | None, timeout: int = 1800) -> bool:
        """Attempt one claim and give the Worker a guard for its own effects."""
        leadership = self._leadership

        def guard() -> None:
            if leadership.is_held() is not True:
                raise PermissionError(
                    "Dispatch leadership lost; reconcile in-flight work"
                )

        try:
            if not leadership.try_acquire():
                return False
            resolved_base_sha: str | None = None
            needs_base = getattr(self._dispatch, "needs_base_sha", None)
            if (
                self._base_sha_resolver is not None
                and callable(needs_base)
                and needs_base(task_ids)
            ):
                resolved_base_sha = self._base_sha_resolver.resolve_base_sha(REPOSITORY)
            if resolved_base_sha is not None:
                claim = _fenced(
                    guard,
                    self._dispatch.claim,
                    task_ids,
                    timeout,
                    track_pre_launch=True,
                    resolved_base_sha=resolved_base_sha,
                )
            else:
                claim = _fenced(
                    guard,
                    self._dispatch.claim,
                    task_ids,
                    timeout,
                    track_pre_launch=True,
                )
            if claim is None:
                return False
            context: DispatchAssignment | None = None
            worker_started = False
            try:
                with dispatch_budget(claim.deadline):
                    context = _fenced(
                        guard, self._assignment.get_coder_assignment, claim.task_id
                    )
                    validate_dispatch_eligibility(
                        completed_review_rounds=context["completed_review_rounds"],
                        claimed_round=claim.round_number,
                        status=context["status"],
                        current_head_sha=context["current_head_sha"],
                        base_sha=context["base_sha"],
                        claimed_input_sha=claim.input_sha,
                    )
                    if (
                        task_ids is not None and claim.task_id not in task_ids
                    ) or context.get("task_id") != claim.task_id:
                        raise RuntimeContractError(
                            "dispatch outside exact task allowlist"
                        )
                    worker_started = True
                    execution = _fenced(
                        guard, self._agent_execution.execute, claim, context, guard
                    )
                    _fenced(
                        guard,
                        self._dispatch.finish,
                        claim.dispatch_id,
                        execution.head_sha,
                    )
            except BaseException as exc:
                # A lost owner leaves the active slot for operator reconciliation.
                blocked = False
                if leadership.is_held() is True:
                    pre_publish = _is_pre_publish_failure(
                        exc, worker_started=worker_started
                    )
                    try:
                        detail = _format_block_detail(exc)
                    except BaseException:
                        detail = None
                    exhausted = (
                        getattr(exc, "local_test_retry_exhausted", False) is True
                    )
                    handoff_only = (
                        getattr(exc, "handoff_only_escalation", False) is True
                    )
                    should_escalate = exhausted or handoff_only
                    if should_escalate:
                        if handoff_only:
                            summary = sanitize_notification_text(
                                getattr(exc, "handoff_only_reason", ""),
                                max_length=280,
                            )
                            reason = (
                                summary
                                if summary
                                else "handoff_only_output: coder modified only .handoff file"
                            )
                        else:
                            summary = sanitize_notification_text(
                                getattr(exc, "local_test_failure_summary", ""),
                                max_length=280,
                            )
                            reason = (
                                f"local_test_retry_exhausted: {summary}"
                                if summary
                                else "local_test_retry_exhausted"
                            )
                        _fenced(
                            guard,
                            self._dispatch.escalate_local_test_failure,
                            claim.dispatch_id,
                            claim.task_id,
                            reason,
                        )
                    else:
                        _fenced(
                            guard,
                            _block_dispatch,
                            self._dispatch,
                            claim.dispatch_id,
                            detail,
                            pre_publish=pre_publish,
                        )
                    blocked = True
                    if isinstance(exc, Exception):
                        status = (
                            DispatchStatus.PRE_PUBLISH_BLOCKED.value
                            if pre_publish
                            else DispatchStatus.BLOCKED.value
                        )
                        setattr(
                            exc,
                            "dispatch_blocked_notice",
                            DispatchBlockedNotice(
                                task_id=claim.task_id,
                                dispatch_id=claim.dispatch_id,
                                status=("ESCALATED" if should_escalate else status),
                                slot_released=(
                                    True if should_escalate else pre_publish
                                ),
                            ),
                        )
                if (
                    blocked
                    and isinstance(exc, Exception)
                    and self._owner_notifier is not None
                ):
                    self._notify_blocked(
                        claim=claim,
                        context=context,
                        exc=exc,
                        escalated=(
                            getattr(exc, "local_test_retry_exhausted", False) is True
                            or getattr(exc, "handoff_only_escalation", False) is True
                        ),
                    )
                raise
            # Finish has committed. Cleanup failure leaves it terminal and the
            # engine pin available for explicit operator recovery.
            try:
                _fenced(
                    guard,
                    self._agent_execution.release_engine,
                    claim.dispatch_id,
                    execution,
                )
            except Exception as exc:
                logger.error(
                    "dispatch_cleanup_unconfirmed task_id=%s dispatch_id=%s error_type=%s detail=%s",
                    claim.task_id,
                    claim.dispatch_id,
                    type(exc).__name__,
                    sanitize_log_text(str(exc), max_length=300),
                    extra={
                        "event": "dispatch_cleanup_unconfirmed",
                        "task_id": claim.task_id,
                        "dispatch_id": claim.dispatch_id,
                        "phase": "finalize",
                        "error_type": type(exc).__name__,
                    },
                )
                raise DispatchCleanupUnconfirmedError(
                    "terminal dispatch cleanup unconfirmed; reconcile engine pin"
                ) from None
            return True
        finally:
            leadership.release()

    def list_blocked_dispatches(
        self, task_ids: set[str] | None = None
    ) -> tuple[BlockedDispatchSummary, ...]:
        list_fn = getattr(self._dispatch, "list_blocked_dispatches", None)
        if not callable(list_fn):
            return ()
        items = list_fn(task_ids)
        return tuple(items) if isinstance(items, (tuple, list)) else ()

    def _notify_blocked(
        self,
        *,
        claim: DispatchClaim,
        context: DispatchAssignment | None,
        exc: Exception,
        escalated: bool = False,
    ) -> None:
        repository = "unknown"
        if isinstance(context, Mapping):
            details = context.get("details")
            task = getattr(getattr(details, "context", None), "task", None)
            repo = getattr(task, "repository", None)
            if isinstance(repo, str) and repo.strip():
                repository = repo.strip()
        raw_msg = sanitize_notification_text(str(exc), max_length=300)
        reason = f"{type(exc).__name__}: {raw_msg}" if raw_msg else type(exc).__name__
        try:
            assert self._owner_notifier is not None
            self._owner_notifier.notify(
                OwnerNotification(
                    event_type="ESCALATED" if escalated else "BLOCKED",
                    task_id=claim.task_id,
                    repository=repository,
                    head_sha=claim.input_sha,
                    dispatch_id=claim.dispatch_id,
                    reason=reason,
                )
            )
        except Exception as notify_exc:
            logger.warning(
                "Best-effort owner notification failed for task=%s dispatch=%s event=BLOCKED error_type=%s detail=%s",
                claim.task_id,
                claim.dispatch_id,
                type(notify_exc).__name__,
                sanitize_log_text(str(notify_exc), max_length=300),
                extra={
                    "event": "owner_notification_failed",
                    "task_id": claim.task_id,
                    "dispatch_id": claim.dispatch_id,
                    "phase": "dispatch",
                    "error_type": type(notify_exc).__name__,
                },
            )
