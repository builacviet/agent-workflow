"""Layer: Application
Responsibility: Orchestrate one autonomous TL review pass using injected ports.
Dependencies: Application review/runtime contracts and Domain review policy.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast, get_args

from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.application.notifications import (
    IOwnerNotifier,
    OwnerNotification,
)
from agent_workflow.application.review.bundle import (
    IReviewBundleBuilder,
    IReviewExecutor,
    ReviewExecutionRequest,
    ReviewVerdictPayload,
)
from agent_workflow.application.review.ports import IReviewAttemptExpirer
from agent_workflow.application.review.publisher import (
    IGitHubReviewPublisher,
    IReviewPrNumberReader,
    ReviewPublishRequest,
)
from agent_workflow.application.review.use_cases.claim_review import ClaimReviewUseCase
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextInput,
    GetReviewContextOutput,
    GetReviewContextUseCase,
)
from agent_workflow.application.review.use_cases.list_review_queue import (
    ListReviewQueueUseCase,
)
from agent_workflow.application.review.use_cases.submit_review import (
    SubmitReviewUseCase,
)
from agent_workflow.application.review.use_cases.write_contracts import (
    ClaimReviewInput,
    FindingSeverity,
    Resolution,
    ReviewFinding,
    ReviewSubmission,
    SubmitReviewInput,
)
from agent_workflow.application.runtime.dtos import RuntimeSpec
from agent_workflow.application.runtime.prompts import load_and_format_instructions
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.review.policy import (
    NON_BLOCKING_FINDING_SEVERITIES,
    verdict_allowed,
)
from agent_workflow.domain.states import WorkflowStatus

logger = logging.getLogger(__name__)

_ALLOWED_VERDICTS: Mapping[str, WorkflowStatus] = {
    WorkflowStatus.APPROVED.value: WorkflowStatus.APPROVED,
    WorkflowStatus.CHANGES_REQUESTED.value: WorkflowStatus.CHANGES_REQUESTED,
    WorkflowStatus.ESCALATED.value: WorkflowStatus.ESCALATED,
}

_FINDING_REQUIRED_KEYS = frozenset(
    (
        "finding_id",
        "severity",
        "acceptance_criterion",
        "file_path",
        "description",
        "suggested_correction",
        "required_verification",
    )
)
_FINDING_ALLOWED_KEYS = _FINDING_REQUIRED_KEYS | {"line"}


@dataclass(frozen=True)
class RunReviewPassInput:
    task_id: str | None = None
    requested_effort: str | None = None

    def __post_init__(self) -> None:
        if self.task_id is not None and (
            not isinstance(self.task_id, str) or not self.task_id.strip()
        ):
            raise InvalidApplicationRequestError("task_id must be a non-blank string")
        if self.requested_effort is not None and (
            not isinstance(self.requested_effort, str)
            or not self.requested_effort.strip()
        ):
            raise InvalidApplicationRequestError(
                "requested_effort must be a non-blank string"
            )


@dataclass(frozen=True)
class RunReviewPassOutput:
    reviewed: bool
    task_id: str | None = None
    reviewed_head_sha: str | None = None
    review_round: int | None = None
    verdict: str | None = None
    review_id: str | None = None
    bundle_path: Path | None = None
    github_review_url: str | None = None


def _parse_finding(raw: object) -> ReviewFinding:
    if isinstance(raw, ReviewFinding):
        return raw
    if not isinstance(raw, Mapping):
        raise InvalidApplicationRequestError("each finding must be a mapping")
    keys = set(raw)
    if not _FINDING_REQUIRED_KEYS <= keys or not keys <= _FINDING_ALLOWED_KEYS:
        raise InvalidApplicationRequestError("finding has missing or unsupported keys")
    severity = raw["severity"]
    if not isinstance(severity, str) or severity not in get_args(FindingSeverity):
        raise InvalidApplicationRequestError("invalid finding severity")
    line = raw.get("line")
    if line is not None and (type(line) is not int or line < 1):
        raise InvalidApplicationRequestError("finding line must be a positive integer")
    raw_finding_id = raw["finding_id"]
    finding_id = (
        raw_finding_id.strip()
        if isinstance(raw_finding_id, str) and raw_finding_id.strip()
        else "__PENDING_NORMALIZE__"
    )
    return ReviewFinding(
        finding_id=finding_id,
        severity=cast(FindingSeverity, severity),
        acceptance_criterion=cast(str, raw["acceptance_criterion"]),
        file_path=cast(str, raw["file_path"]),
        description=cast(str, raw["description"]),
        suggested_correction=cast(str, raw["suggested_correction"]),
        required_verification=cast(str, raw["required_verification"]),
        line=line,
    )


def _normalize_finding_ids(
    findings: tuple[ReviewFinding, ...],
    *,
    task_id: str,
    review_round: int,
    prior_finding_ids: set[str],
) -> tuple[ReviewFinding, ...]:
    """Ensure every finding has a non-blank, unique finding_id."""
    seen_ids = set(prior_finding_ids)
    normalized: list[ReviewFinding] = []
    for index, finding in enumerate(findings, start=1):
        candidate = (
            finding.finding_id.strip() if isinstance(finding.finding_id, str) else ""
        )
        if (
            not candidate
            or candidate == "__PENDING_NORMALIZE__"
            or candidate in seen_ids
        ):
            suffix = 0
            base = f"{task_id}-R{review_round}-{index}"
            while True:
                candidate = base if suffix == 0 else f"{base}-{suffix}"
                if candidate not in seen_ids:
                    break
                suffix += 1
        seen_ids.add(candidate)
        if candidate != finding.finding_id:
            finding = replace(finding, finding_id=candidate)
        normalized.append(finding)
    return tuple(normalized)


def validate_verdict_payload(
    payload: object,
    *,
    review_round: int,
    prior_finding_ids: set[str],
    task_id: str = "TASK",
) -> tuple[WorkflowStatus, str, tuple[ReviewFinding, ...], dict[str, Resolution]]:
    """Strictly validate reviewer output before persisting; fail closed on any anomaly."""
    if not isinstance(payload, ReviewVerdictPayload):
        raise InvalidApplicationRequestError("invalid reviewer verdict payload")

    raw_verdict = payload.verdict
    if isinstance(raw_verdict, WorkflowStatus):
        raw_verdict = raw_verdict.value
    if not isinstance(raw_verdict, str) or raw_verdict not in _ALLOWED_VERDICTS:
        raise InvalidApplicationRequestError("invalid review verdict")
    verdict = _ALLOWED_VERDICTS[raw_verdict]

    if not isinstance(payload.summary, str) or not payload.summary.strip():
        raise InvalidApplicationRequestError("review summary must be non-empty")
    summary = payload.summary.strip()

    if not isinstance(payload.findings, list | tuple):
        raise InvalidApplicationRequestError("findings must be a list or tuple")
    findings = tuple(_parse_finding(item) for item in payload.findings)
    blocking_count = payload.blocking_count
    if type(blocking_count) is not int or blocking_count < 0:
        raise InvalidApplicationRequestError(
            "blocking_count must be a non-negative integer"
        )
    if verdict is WorkflowStatus.APPROVED and (
        blocking_count > 0
        or any(
            finding.severity not in {"low", "minor", "suggestion"}
            for finding in findings
        )
    ):
        raise BusinessRuleError("approval cannot include blocking findings")

    if not isinstance(payload.prior_resolutions, Mapping):
        raise InvalidApplicationRequestError("prior_resolutions must be a mapping")
    allowed_resolutions = set(get_args(Resolution))
    resolutions: dict[str, Resolution] = {}
    for key, value in payload.prior_resolutions.items():
        if (
            not isinstance(key, str)
            or not key.strip()
            or not isinstance(value, str)
            or value not in allowed_resolutions
        ):
            raise InvalidApplicationRequestError("invalid prior resolution")
        resolutions[key] = cast(Resolution, value)

    findings = _normalize_finding_ids(
        findings,
        task_id=task_id,
        review_round=review_round,
        prior_finding_ids=prior_finding_ids,
    )

    verdict_allowed(
        review_round,
        verdict,
        prior_finding_ids,
        dict(resolutions),
        [
            finding.finding_id
            for finding in findings
            if verdict is not WorkflowStatus.APPROVED
            or finding.severity not in NON_BLOCKING_FINDING_SEVERITIES
        ],
    )
    return verdict, summary, findings, resolutions


class RunReviewPassUseCase:
    """Select one READY_IN_REVIEW task, stage evidence, run ephemeral reviewer, persist verdict."""

    def __init__(
        self,
        *,
        list_queue: ListReviewQueueUseCase,
        get_context: GetReviewContextUseCase,
        claim_review: ClaimReviewUseCase,
        submit_review: SubmitReviewUseCase,
        bundle_builder: IReviewBundleBuilder,
        executor: IReviewExecutor,
        resolve_runtime_spec: Callable[[GetReviewContextOutput], RuntimeSpec],
        reviewer: str = "reviewer",
        github_publisher: IGitHubReviewPublisher | None = None,
        pr_number_reader: IReviewPrNumberReader | None = None,
        owner_notifier: IOwnerNotifier | None = None,
        reviewer_instruction_paths: tuple[str, str] | None = None,
        repo_path: Path | None = None,
        attempt_expirer: IReviewAttemptExpirer | None = None,
    ) -> None:
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise InvalidApplicationRequestError("reviewer identity must be non-blank")
        if reviewer_instruction_paths is not None and (
            not isinstance(reviewer_instruction_paths, tuple)
            or len(reviewer_instruction_paths) != 2
            or not all(
                isinstance(p, str) and p.strip() for p in reviewer_instruction_paths
            )
        ):
            raise InvalidApplicationRequestError(
                "reviewer_instruction_paths must be a 2-tuple of non-blank paths"
            )
        self._list_queue = list_queue
        self._get_context = get_context
        self._claim_review = claim_review
        self._submit_review = submit_review
        self._bundle_builder = bundle_builder
        self._executor = executor
        self._resolve_runtime_spec = resolve_runtime_spec
        self._reviewer = reviewer
        self._github_publisher = github_publisher
        self._pr_number_reader = pr_number_reader
        self._owner_notifier = owner_notifier
        self._reviewer_instruction_paths = reviewer_instruction_paths
        self._repo_path = repo_path
        self._attempt_expirer = attempt_expirer

    def execute(self, request: RunReviewPassInput | None = None) -> RunReviewPassOutput:
        req = request if request is not None else RunReviewPassInput()
        task_id = req.task_id
        if task_id is None:
            queue = self._list_queue.execute(req.requested_effort)
            if not queue:
                return RunReviewPassOutput(reviewed=False)
            task_id = queue[0].task_id

        context = self._get_context.execute(GetReviewContextInput(task_id=task_id))
        head_sha = context.task.current_head_sha
        if not isinstance(head_sha, str) or not head_sha.strip():
            raise BusinessRuleError("task has no current_head_sha to review")

        claim = self._claim_review.execute(
            ClaimReviewInput(
                task_id=task_id,
                expected_head_sha=head_sha,
                reviewer=self._reviewer,
            )
        )

        staged = self._bundle_builder.build_and_stage(
            attempt_id=claim.claim_token,
            context=context,
            head_sha=claim.reviewed_sha,
            review_round=claim.review_round,
        )

        instructions: str | None = None
        if self._reviewer_instruction_paths is not None:
            if self._repo_path is None:
                raise InvalidApplicationRequestError(
                    "repo_path is required when reviewer_instruction_paths is configured"
                )
            instructions = load_and_format_instructions(
                self._repo_path,
                role_path=self._reviewer_instruction_paths[0],
                phase_path=self._reviewer_instruction_paths[1],
            )

        try:
            runtime_spec = self._resolve_runtime_spec(context)
            payload = self._executor.execute(
                ReviewExecutionRequest(
                    attempt_id=claim.claim_token,
                    task_id=task_id,
                    reviewed_head_sha=claim.reviewed_sha,
                    review_round=claim.review_round,
                    bundle_path=staged.bundle_path,
                    runtime_spec=runtime_spec,
                    instructions=instructions,
                )
            )
        except (
            RuntimeAdmissionError,
            RuntimeContractError,
            RuntimeExecutionError,
        ):
            if self._attempt_expirer is not None:
                try:
                    self._attempt_expirer.expire_attempt(claim.claim_token)
                except Exception as expire_exc:
                    logger.warning(
                        "Best-effort review attempt expiry failed for task=%s claim=%s (%s)",
                        task_id,
                        claim.claim_token,
                        type(expire_exc).__name__,
                    )
            raise

        prior_finding_ids = {
            finding.finding_id
            for previous in context.previous_reviews
            for finding in previous.findings
        }
        verdict, summary, findings, resolutions = validate_verdict_payload(
            payload,
            review_round=claim.review_round,
            prior_finding_ids=prior_finding_ids,
            task_id=task_id,
        )

        submission = ReviewSubmission(
            task_id=task_id,
            claim_token=claim.claim_token,
            reviewed_head_sha=claim.reviewed_sha,
            review_round=claim.review_round,
            verdict=verdict,
            summary=summary,
            findings=findings,
            prior_resolutions=resolutions,
            requested_effort=context.task.requested_effort,
            actual_effort=payload.actual_effort,
            verification_evidence=payload.verification_evidence,
        )
        submitted = self._submit_review.execute(
            SubmitReviewInput(submission=submission, reviewer=self._reviewer)
        )

        github_review_url: str | None = None
        if self._github_publisher is not None and self._pr_number_reader is not None:
            pr_number = self._pr_number_reader.read_pr_number(
                task_id, claim.reviewed_sha
            )
            if type(pr_number) is int and pr_number > 0:
                published = self._github_publisher.publish(
                    ReviewPublishRequest(
                        task_id=task_id,
                        repository=context.task.repository,
                        pr_number=pr_number,
                        reviewed_head_sha=claim.reviewed_sha,
                        review_round=claim.review_round,
                        verdict=verdict,
                        summary=summary,
                        findings=findings,
                        prior_resolutions=resolutions,
                    )
                )
                github_review_url = published.html_url

        if self._owner_notifier is not None and verdict in {
            WorkflowStatus.APPROVED,
            WorkflowStatus.ESCALATED,
        }:
            event_type = (
                "APPROVED" if verdict is WorkflowStatus.APPROVED else "ESCALATED"
            )
            try:
                self._owner_notifier.notify(
                    OwnerNotification(
                        event_type=event_type,
                        task_id=task_id,
                        repository=context.task.repository,
                        head_sha=claim.reviewed_sha,
                        pr_url=github_review_url,
                        review_round=claim.review_round,
                        summary=summary,
                    )
                )
            except Exception as exc:
                logger.warning(
                    "Best-effort owner notification failed for task=%s event=%s (%s)",
                    task_id,
                    event_type,
                    type(exc).__name__,
                )

        return RunReviewPassOutput(
            reviewed=True,
            task_id=task_id,
            reviewed_head_sha=claim.reviewed_sha,
            review_round=claim.review_round,
            verdict=submitted.verdict,
            review_id=submitted.review_id,
            bundle_path=staged.bundle_path,
            github_review_url=github_review_url,
        )
