"""Layer: Application
Responsibility: Reconcile CI, PR closure and ready queued work under leadership.
Dependencies: CI ports, application recording use cases and Domain policies.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping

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
from agent_workflow.application.ci.verification import _head, verify_ci
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.notifications import IOwnerNotifier, OwnerNotification
from agent_workflow.domain.ci_evidence import (
    REQUIRED_CI_CHECK_NAMES,
    REQUIRED_CI_JOB_SET,
    CiEvidence,
    PrClosureTarget,
)
from agent_workflow.domain.exceptions import DomainError
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.workflow_identity import REPOSITORY, validate_sha
from agent_workflow.observability.redaction import sanitize_log_text

_LOGGER = logging.getLogger(__name__)
_DEFAULT_PR_RECONCILIATION_INTERVAL_SECONDS = 240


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
        required_check_names: frozenset[str] = REQUIRED_CI_JOB_SET,
        repair_requester: RequestCiRepairUseCase | None = None,
        notifier: IOwnerNotifier | None = None,
        pr_reconciliation_interval_seconds: float = (
            _DEFAULT_PR_RECONCILIATION_INTERVAL_SECONDS
        ),
    ):
        if type(installation_id) is not int or installation_id <= 0:
            raise InvalidApplicationRequestError("invalid Controller installation ID")
        if checks.installation_id != installation_id:
            raise InvalidApplicationRequestError(
                "Controller checks installation differs from App"
            )
        if (
            isinstance(pr_reconciliation_interval_seconds, bool)
            or not isinstance(pr_reconciliation_interval_seconds, (int, float))
            or not 180 <= pr_reconciliation_interval_seconds <= 300
        ):
            raise InvalidApplicationRequestError(
                "PR reconciliation interval must be between 180 and 300 seconds"
            )
        if check_name not in REQUIRED_CI_CHECK_NAMES:
            raise InvalidApplicationRequestError("only approved V1 check may pass CI")
        if (
            not isinstance(required_check_names, frozenset)
            or not required_check_names
            or not required_check_names <= REQUIRED_CI_JOB_SET
        ):
            raise InvalidApplicationRequestError("only approved V1 jobs may pass CI")
        self.reader = reader
        self.checks = checks
        self.recorder = recorder
        self.acknowledger = acknowledger
        self.leadership = leadership
        self.installation_id = installation_id
        self.check_name = check_name
        self.required_check_names = required_check_names
        self.repair_requester = repair_requester
        self.notifier = notifier
        self.pr_reconciliation_interval_seconds = float(
            pr_reconciliation_interval_seconds
        )

    def _handle_ci_failure(
        self, tracked, request: CiRequest, evidence: CiEvidence
    ) -> None:
        if self.repair_requester is None:
            return
        if tracked.repair_heads < MAX_CI_REPAIR_ROUNDS:
            summary = extract_failure_summary_for_check(
                self.checks,
                request,
                reason=evidence.reason,
                check_names=self.required_check_names,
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
        block_exhausted = getattr(self.repair_requester, "block_exhausted", None)
        if callable(block_exhausted):
            self.leadership.require_owner()
            block_exhausted(
                task_id=tracked.task_id,
                pr_number=tracked.pr_number,
                head_sha=tracked.head_sha,
                repair_heads=tracked.repair_heads,
            )
            self.leadership.require_owner()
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
            except Exception as exc:
                _LOGGER.warning(
                    "ci_repair_limit_notification_failed task_id=%s pr_number=%s error_type=%s detail=%s",
                    tracked.task_id,
                    tracked.pr_number,
                    type(exc).__name__,
                    sanitize_log_text(str(exc), max_length=300),
                    extra={
                        "event": "ci_repair_limit_notification_failed",
                        "task_id": tracked.task_id,
                        "phase": "ci",
                        "error_type": type(exc).__name__,
                    },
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
                allowed_check_names=REQUIRED_CI_CHECK_NAMES,
                failure_history_complete=True,
                previous_failure_for_sha=self.reader.previous_failure(
                    request.task_id,
                    request.expected_head_sha,
                ),
                required_check_names=self.required_check_names,
            )
            self.leadership.require_owner()
            self.recorder.execute(evidence)
            self.leadership.require_owner()
            if evidence.verdict == "FAILURE":
                self._handle_ci_failure(tracked, request, evidence)
            observed.append(evidence)
        return tuple(observed)

    def _observe_pr_closure(self, target: PrClosureTarget) -> bool:
        """Return True only when current GitHub state was safely reconciled."""
        try:
            pr = self.checks.get_pull_request(REPOSITORY, target.pr_number)
            head = _head(pr, REPOSITORY, target.pr_number)
            if (
                head is None
                or type(pr.get("number")) is not int
                or type(pr.get("merged")) is not bool
            ):
                return False
            is_open = pr.get("state") == "open" and not pr["merged"]
            if not is_open and (pr.get("state") != "closed" or head != target.head_sha):
                return False
            base, source = pr["base"], pr["head"]
            source_repo = source.get("repo")
            if not is_open and (
                base.get("ref") != "main"
                or source.get("ref") != target.branch
                or not isinstance(source_repo, Mapping)
                or source_repo.get("full_name") != REPOSITORY
            ):
                return False
        except PermissionError:
            raise
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return False
        merge_commit_sha: str | None = None
        if not is_open and pr["merged"]:
            raw_merge_sha = pr.get("merge_commit_sha")
            if not isinstance(raw_merge_sha, str):
                return False
            try:
                validate_sha(raw_merge_sha)
            except DomainError:
                return False
            merge_commit_sha = raw_merge_sha
        status = WorkflowStatus.MERGED if pr["merged"] else WorkflowStatus.CANCELLED
        self.leadership.require_owner()
        recorded = (
            self.recorder.record_pr_open(target)
            if is_open
            else self.recorder.record_pr_closure(
                target, status, merge_commit_sha=merge_commit_sha
            )
        )
        self.leadership.require_owner()
        return recorded

    def _reconcile_pr_closures(
        self, pr_numbers: tuple[int, ...] | None, due_before: float | None = None
    ) -> bool:
        """Scan current bindings in bounded keyset pages; retry uncertain reads."""
        after_task = None
        complete = True
        while True:
            targets = self.reader.pr_closure_targets(pr_numbers, after_task, due_before)
            for target in targets:
                if not self._observe_pr_closure(target):
                    complete = False
            if len(targets) < 32:
                return complete
            after_task = targets[-1].task_id

    def _acknowledge(self, delivery_id: str) -> None:
        self.leadership.require_owner()
        self.acknowledger.execute(delivery_id)
        self.leadership.require_owner()

    def _promote_ready_queued_task(self) -> None:
        if self.recorder.has_ready_queued_task() is not True:
            return
        try:
            main_head_sha = self.checks.get_main_head_sha(REPOSITORY)
            validate_sha(main_head_sha)
        except PermissionError:
            raise
        except Exception as exc:
            # Never include transport exception text: it may contain credentials.
            _LOGGER.warning(
                "queued_main_head_unavailable error_type=%s",
                sanitize_log_text(type(exc).__name__, max_length=100),
            )
            return
        self.leadership.require_owner()
        self.recorder.promote_ready_queued_task(main_head_sha)
        self.leadership.require_owner()

    def execute(self, *, startup: bool = False) -> tuple[CiEvidence, ...]:
        """Reconcile all pending notifications once, not once per webhook row.

        An unavailable GitHub API leaves events pending for future retries.
        Startup can recheck tracked work even after a crash before inbox wake.
        A periodic PR-only scan recovers missed closure events during watch.
        An incomplete scan is retried until its API reads resolve.
        """
        with self.leadership.acquired_scope():
            notifications = self.reader.pending_events()
            for event in notifications:
                if (
                    event.repository != REPOSITORY
                    or event.installation_id != self.installation_id
                    or (event.event, event.action)
                    not in {
                        ("pull_request", "synchronize"),
                        ("pull_request", "closed"),
                        ("workflow_run", "completed"),
                    }
                ):
                    raise InvalidApplicationRequestError(
                        "CI inbox has incompatible notification"
                    )
            closed = [event for event in notifications if event.action == "closed"]
            ci_events = [event for event in notifications if event.action != "closed"]
            settled_prs = {}
            for event in closed:
                if event.subject_id not in settled_prs:
                    settled_prs[event.subject_id] = self._reconcile_pr_closures(
                        (event.subject_id,)
                    )
                if settled_prs[event.subject_id]:
                    self._acknowledge(event.delivery_id)
            # A fresh composition on each unified-watch tick shares durable cadence.
            # Targeted close events take priority; the next tick scans other bindings.
            if not closed:
                due_before = (
                    None
                    if startup
                    else time.time() - self.pr_reconciliation_interval_seconds
                )
                self._reconcile_pr_closures(None, due_before)
            observations = self.observe_all() if startup or ci_events else ()
            # BLOCKED evidence keeps the signed wake-up for a future observation.
            if not any(e.verdict == "BLOCKED" for e in observations):
                for notification in ci_events:
                    self._acknowledge(notification.delivery_id)
            # Closure recording has already promoted merge-dependent children.
            self._promote_ready_queued_task()
            return observations
