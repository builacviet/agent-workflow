"""Layer: Application
Responsibility: Define corrective publish PR comment DTOs, port, idempotency marker, and zero-LLM formatter.
Dependencies: Standard library and Application exceptions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from agent_workflow.application.exceptions import InvalidApplicationRequestError

MAX_CORRECTIVE_COMMENT_CHARS = 2000
DEFAULT_MAX_CI_REPAIR_ATTEMPTS = 2
CorrectiveCommentKind = Literal["review", "ci_repair"]


@dataclass(frozen=True)
class CorrectiveCommentRequest:
    """Immutable request to post a zero-LLM PR conversation comment after corrective push."""

    task_id: str
    repository: str
    pr_number: int
    review_round: int
    head_sha: str
    previous_reviewed_sha: str | None = None
    branch: str | None = None
    unresolved_findings_count: int = 0
    test_summary: str | None = None
    comment_kind: CorrectiveCommentKind = "review"
    ci_repair_attempt: int | None = None
    max_ci_repair_attempts: int = DEFAULT_MAX_CI_REPAIR_ATTEMPTS


@dataclass(frozen=True)
class CorrectiveCommentResult:
    """Outcome of posting (or deduplicating) a corrective publish PR comment."""

    published: bool
    duplicate: bool
    comment_id: int | None = None
    html_url: str | None = None


class ICorrectivePrCommenter(Protocol):
    def post_comment(
        self, request: CorrectiveCommentRequest
    ) -> CorrectiveCommentResult:
        """Post an idempotent zero-LLM PR conversation comment after corrective push."""
        ...


def corrective_comment_marker(task_id: str, review_round: int, head_sha: str) -> str:
    """Build the deterministic hidden HTML marker used for idempotent comment checks."""
    return (
        f"<!-- wfc-corrective-publish task={task_id} "
        f"round={review_round} sha={head_sha} -->"
    )


def _sanitize_text(value: str) -> str:
    return "".join(
        char if ord(char) >= 32 or char in "\r\n\t" else " " for char in value
    ).strip()


def format_corrective_comment_markdown(request: CorrectiveCommentRequest) -> str:
    """Format a concise, deterministic zero-LLM Markdown PR comment bounded to 2000 chars."""
    if not isinstance(request.task_id, str) or not request.task_id.strip():
        raise InvalidApplicationRequestError("task_id must not be blank")
    if not isinstance(request.repository, str) or "/" not in request.repository:
        raise InvalidApplicationRequestError("repository must be owner/name")
    if type(request.pr_number) is not int or request.pr_number <= 0:
        raise InvalidApplicationRequestError("pr_number must be a positive integer")
    if type(request.review_round) is not int or request.review_round <= 0:
        raise InvalidApplicationRequestError("review_round must be a positive integer")
    if request.comment_kind not in ("review", "ci_repair"):
        raise InvalidApplicationRequestError(
            "comment_kind must be 'review' or 'ci_repair'"
        )
    if request.comment_kind == "ci_repair":
        if type(request.ci_repair_attempt) is not int or request.ci_repair_attempt <= 0:
            raise InvalidApplicationRequestError(
                "ci_repair_attempt must be a positive integer for ci_repair comments"
            )
        if (
            type(request.max_ci_repair_attempts) is not int
            or request.max_ci_repair_attempts <= 0
        ):
            raise InvalidApplicationRequestError(
                "max_ci_repair_attempts must be a positive integer"
            )
    if not isinstance(request.head_sha, str) or not request.head_sha.strip():
        raise InvalidApplicationRequestError("head_sha must not be blank")

    task_id = _sanitize_text(request.task_id)
    repository = _sanitize_text(request.repository)
    head_sha = _sanitize_text(request.head_sha)
    short_sha = head_sha[:7]
    commit_url = f"https://github.com/{repository}/commit/{head_sha}"
    marker = corrective_comment_marker(task_id, request.review_round, head_sha)
    heading = (
        f"### CI Auto-Repair Fix Pushed — Attempt {request.ci_repair_attempt}/{request.max_ci_repair_attempts}"
        if request.comment_kind == "ci_repair"
        else f"### Corrective Fix Pushed — Round {request.review_round}"
    )

    lines: list[str] = [
        marker,
        heading,
        "",
        f"- **Task:** `{task_id}`",
        f"- **Commit:** [`{short_sha}`]({commit_url}) (`{head_sha}`)",
    ]
    if isinstance(request.branch, str) and request.branch.strip():
        lines.append(f"- **Branch:** `{_sanitize_text(request.branch)}`")
    if (
        isinstance(request.previous_reviewed_sha, str)
        and request.previous_reviewed_sha.strip()
    ):
        prev_sha = _sanitize_text(request.previous_reviewed_sha)
        lines.append(f"- **Previous Reviewed SHA:** `{prev_sha}`")
    if request.unresolved_findings_count > 0:
        lines.append(
            f"- **Findings Addressed:** {request.unresolved_findings_count} unresolved finding(s) from prior review"
        )
    if isinstance(request.test_summary, str) and request.test_summary.strip():
        lines.append(
            f"- **Scoped Verification:** {_sanitize_text(request.test_summary)}"
        )

    body = "\n".join(lines)
    if len(body) > MAX_CORRECTIVE_COMMENT_CHARS:
        body = body[: MAX_CORRECTIVE_COMMENT_CHARS - 3].rstrip() + "..."
    return body
