"""Reconcile pending GitHub notifications with trusted, fresh CI evidence."""

from __future__ import annotations

import logging

from agent_workflow.application.ci.dtos import CiRequest
from agent_workflow.application.ci.failure_summary import (
    extract_failure_summary_for_check,
)
from agent_workflow.application.ci.ports import (
    ICiChecksReader,
    ICiLeadershipScope,
    ICiReconciliationReader,
)
from agent_workflow.application.ci.use_cases.acknowledge_ci_event import (
    AcknowledgeCiEventUseCase,
)
from agent_workflow.application.ci.use_cases.record_ci_evidence import (
    RecordCiEvidenceUseCase,
)
from agent_workflow.application.ci.use_cases.request_ci_repair import (
    MAX_CI_REPAIR_ROUNDS,
    RequestCiRepairUseCase,
)
from agent_workflow.application.ci.verification import verify_ci
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.notifications import IOwnerNotifier, OwnerNotification
from agent_workflow.domain.ci_evidence import CiEvidence
from agent_workflow.domain.workflow_identity import REPOSITORY

_LOGGER = logging.getLogger(__name__)


class ReconcileCiUseCase:
    def __init__(
        self,
        reader: ICiReconciliationReader,
        checks: ICiChecksReader,
        *,
        recorder: RecordCiEvidenceUseCase,
        acknowledger: AcknowledgeCiEventUseCase,
        leadership: ICiLeadershipScope,
        installation_id: int,
        check_name: str = "Python tests",
        repair_requester: RequestCiRepairUseCase | None = None,
        notifier: IOwnerNotifier | None = None,
    ):
        if type(installation_id) is not int or installation_id <= 0:
            raise InvalidApplicationRequestError("invalid Controller installation ID")
        if checks.installation_id != installation_id:
            raise InvalidApplicationRequestError(
                "Controller checks installation differs from App"
            )
        if check_name != "Python tests":
            raise InvalidApplicationRequestError("only approved V1 check may pass CI")
        self.reader = reader
        self.checks = checks
        self.recorder = recorder
        self.acknowledger = acknowledger
        self.leadership = leadership
        self.installation_id = installation_id
        self.check_name = check_name
        self.repair_requester = repair_requester
        self.notifier = notifier

    def _handle_ci_failure(
        self, tracked, request: CiRequest, evidence: CiEvidence
    ) -> None:
        if self.repair_requester is None:
            return
        if tracked.repair_heads < MAX_CI_REPAIR_ROUNDS:
            summary = extract_failure_summary_for_check(
                self.checks, request, reason=evidence.reason
            )
            self.leadership.require_owner()
            self.repair_requester.execute(
                task_id=tracked.task_id,
                pr_number=tracked.pr_number,
                head_sha=tracked.head_sha,
                repair_heads=tracked.repair_heads,
                failure_summary=summary,
            )
            self.leadership.require_owner()
            return
        _LOGGER.warning(
            "ci_repair_limit_exceeded",
            extra={
                "task_id": tracked.task_id,
                "pr_number": tracked.pr_number,
                "repair_heads": tracked.repair_heads,
            },
        )
        if self.notifier is not None:
            try:
                self.notifier.notify(
                    OwnerNotification(
                        event_type="BLOCKED",
                        task_id=tracked.task_id,
                        repository=REPOSITORY,
                        head_sha=tracked.head_sha,
                        summary=(
                            f"CI failed after {tracked.repair_heads} repair rounds; "
                            "manual intervention required."
                        ),
                        reason="CI_REPAIR_LIMIT_EXCEEDED",
                    )
                )
            except Exception:
                _LOGGER.warning(
                    "ci_repair_limit_notification_failed",
                    extra={"task_id": tracked.task_id},
                )

    def observe_all(self) -> tuple[CiEvidence, ...]:
        """Reconcile only tracked, ready tasks; bounded to 32 per invocation."""
        observed = []
        for tracked in self.reader.tracked():
            request = CiRequest(
                task_id=tracked.task_id,
                repository=REPOSITORY,
                installation_id=self.installation_id,
                pr_number=tracked.pr_number,
                expected_head_sha=tracked.head_sha,
                check_name=self.check_name,
            )
            evidence = verify_ci(
                request,
                self.checks,
                allowed_repository=REPOSITORY,
                allowed_check_names=frozenset({self.check_name}),
                failure_history_complete=True,
                previous_failure_for_sha=self.reader.previous_failure(
                    request.task_id,
                    request.expected_head_sha,
                ),
            )
            self.leadership.require_owner()
            self.recorder.execute(evidence)
            self.leadership.require_owner()
            if evidence.verdict == "FAILURE":
                self._handle_ci_failure(tracked, request, evidence)
            observed.append(evidence)
        return tuple(observed)

    def execute(self, *, startup: bool = False) -> tuple[CiEvidence, ...]:
        """Reconcile all pending notifications once, not once per webhook row.

        An unavailable GitHub API leaves events pending for future retries.
        Startup can recheck tracked work even after a crash before inbox wake.
        No periodic GitHub polling is used when the inbox is empty.
        """
        with self.leadership.acquired_scope():
            notifications = self.reader.pending_events()
            if not notifications and not startup:
                return ()
            for event in notifications:
                if (
                    event.repository != REPOSITORY
                    or event.installation_id != self.installation_id
                    or (event.event, event.action)
                    not in {
                        ("pull_request", "synchronize"),
                        ("workflow_run", "completed"),
                    }
                ):
                    raise InvalidApplicationRequestError(
                        "CI inbox has incompatible notification"
                    )
            observations = self.observe_all()
            # BLOCKED means CI evidence is not terminal, even when GitHub was
            # reachable. Keep the signed wake-up until a fresh observation decides
            # SUCCESS or FAILURE; checks may appear after the webhook arrives.
            if any(e.verdict == "BLOCKED" for e in observations):
                return observations
            for notification in notifications:
                self.leadership.require_owner()
                self.acknowledger.execute(notification.delivery_id)
                self.leadership.require_owner()
            return observations
