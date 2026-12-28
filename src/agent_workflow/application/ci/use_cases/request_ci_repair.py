"""Layer: Application
Responsibility: Transition a CI-failed READY_IN_REVIEW task to CHANGES_REQUESTED (max 2 rounds).
Dependencies: CI repair port, failure summary sanitizer, workflow identity.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from agent_workflow.application.ci.failure_summary import (
    MAX_CI_FAILURE_SUMMARY_LENGTH,
    sanitize_ci_failure_summary,
)
from agent_workflow.application.ci.ports import CiRepairScope
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.domain.exceptions import DomainError
from agent_workflow.domain.workflow_identity import validate_sha

MAX_CI_REPAIR_ROUNDS = 2


class RequestCiRepairUseCase:
    """Fail-closed use case to request a Coder CI repair when repair_heads < 2."""

    def __init__(
        self,
        scope: CiRepairScope,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._scope = scope
        self._clock = clock

    def execute(
        self,
        *,
        task_id: str,
        pr_number: int,
        head_sha: str,
        repair_heads: int,
        failure_summary: str,
    ) -> bool:
        if not isinstance(task_id, str) or not task_id.strip():
            raise InvalidApplicationRequestError("CI repair task id required")
        if type(pr_number) is not int or pr_number < 1:
            raise InvalidApplicationRequestError("CI repair PR number invalid")
        try:
            validate_sha(head_sha)
        except DomainError:
            raise InvalidApplicationRequestError("CI repair HEAD SHA invalid") from None
        if type(repair_heads) is not int or repair_heads < 0:
            raise InvalidApplicationRequestError("CI repair count invalid")
        if repair_heads >= MAX_CI_REPAIR_ROUNDS:
            return False

        sanitized = sanitize_ci_failure_summary(
            failure_summary if isinstance(failure_summary, str) else "",
            max_length=MAX_CI_FAILURE_SUMMARY_LENGTH,
        )
        if not sanitized:
            sanitized = "CI check failed"

        with self._scope() as (uow, repository), uow:
            transitioned = repository.request_repair(
                task_id=task_id,
                pr_number=pr_number,
                head_sha=head_sha,
                repair_round=repair_heads + 1,
                failure_summary=sanitized,
                now=self._clock(),
            )
            if transitioned:
                uow.commit()
            return transitioned

    def block_exhausted(
        self,
        *,
        task_id: str,
        pr_number: int,
        head_sha: str,
        repair_heads: int,
    ) -> bool:
        if not isinstance(task_id, str) or not task_id.strip():
            raise InvalidApplicationRequestError("CI repair task id required")
        if type(pr_number) is not int or pr_number < 1:
            raise InvalidApplicationRequestError("CI repair PR number invalid")
        try:
            validate_sha(head_sha)
        except DomainError:
            raise InvalidApplicationRequestError("CI repair HEAD SHA invalid") from None
        if type(repair_heads) is not int or repair_heads < MAX_CI_REPAIR_ROUNDS:
            return False

        with self._scope() as (uow, repository), uow:
            transitioned = repository.block_repair_exhausted(
                task_id=task_id,
                pr_number=pr_number,
                head_sha=head_sha,
                repair_heads=repair_heads,
                now=self._clock(),
            )
            if transitioned:
                uow.commit()
            return transitioned
