"""Layer: Application
Responsibility: Define GitHub review publish DTOs, ports, verdict mapping, and Markdown formatter.
Dependencies: Standard library, Application review/techlead contracts, and Domain workflow states.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.review.use_cases.write_contracts import (
    Resolution,
    ReviewFinding,
)
from agent_workflow.application.techlead.types import ReviewEvent
from agent_workflow.domain.states import WorkflowStatus

MAX_REVIEW_BODY_CHARS = 2000

_VERDICT_TO_EVENT: Mapping[WorkflowStatus, ReviewEvent] = {
    WorkflowStatus.APPROVED: "APPROVE",
    WorkflowStatus.CHANGES_REQUESTED: "REQUEST_CHANGES",
    WorkflowStatus.ESCALATED: "COMMENT",
}


@dataclass(frozen=True)
class ReviewPublishRequest:
    """Immutable request to publish a committed Tech Lead review verdict to GitHub."""

    task_id: str
    repository: str
    pr_number: int
    reviewed_head_sha: str
    review_round: int
    verdict: WorkflowStatus
    summary: str
    findings: tuple[ReviewFinding, ...] = ()
    prior_resolutions: Mapping[str, Resolution] = field(default_factory=dict)


@dataclass(frozen=True)
class ReviewPublishResult:
    """Outcome of publishing (or deduplicating) a Tech Lead GitHub PR review."""

    published: bool
    duplicate: bool
    review_id: int | None = None
    html_url: str | None = None
    state: str | None = None


class IGitHubReviewPublisher(Protocol):
    def publish(self, request: ReviewPublishRequest) -> ReviewPublishResult:
        """Publish a native GitHub PR review for an exact-HEAD committed verdict."""
        ...


class IReviewPrNumberReader(Protocol):
    def read_pr_number(self, task_id: str, head_sha: str) -> int | None:
        """Read the pull request number associated with a task and exact HEAD SHA."""
        ...


def map_verdict_to_github_event(verdict: WorkflowStatus) -> ReviewEvent:
    """Map an approved review verdict to a GitHub review event; fail closed otherwise."""
    if not isinstance(verdict, WorkflowStatus) or verdict not in _VERDICT_TO_EVENT:
        raise InvalidApplicationRequestError(
            f"Unsupported review verdict for GitHub publication: {verdict!r}"
        )
    return _VERDICT_TO_EVENT[verdict]


def idempotency_marker(task_id: str, review_round: int, reviewed_head_sha: str) -> str:
    """Build the deterministic hidden HTML marker used for idempotent PR review checks."""
    return f"<!-- wfc-tl-review task={task_id} round={review_round} sha={reviewed_head_sha} -->"


def _sanitize_text(value: str) -> str:
    return "".join(
        char if ord(char) >= 32 or char in "\r\n\t" else " " for char in value
    ).strip()


def format_review_markdown(request: ReviewPublishRequest) -> str:
    """Format a concise, deterministic Markdown PR review body bounded to 2000 chars."""
    marker = idempotency_marker(
        request.task_id, request.review_round, request.reviewed_head_sha
    )
    summary = _sanitize_text(request.summary)
    lines: list[str] = [
        marker,
        f"### Tech Lead Review — Round {request.review_round} (`{request.verdict.value}`)",
        "",
        summary,
    ]
    if request.findings:
        lines.append("")
        lines.append("#### Findings")
        for finding in request.findings:
            location = (
                f"{finding.file_path}:{finding.line}"
                if finding.line is not None
                else finding.file_path
            )
            description = _sanitize_text(finding.description)
            correction = _sanitize_text(finding.suggested_correction)
            lines.append(
                f"- **[{finding.severity}] {finding.acceptance_criterion}** "
                f"`{location}`: {description} "
                f"*Suggested correction:* {correction}"
            )

    body = "\n".join(lines)
    if len(body) > MAX_REVIEW_BODY_CHARS:
        body = body[: MAX_REVIEW_BODY_CHARS - 3].rstrip() + "..."
    return body
