"""Layer: Application
Responsibility: Define Owner notification contracts, DTOs, and bounded plain-text formatting.
Dependencies: Python standard library.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Protocol

NotificationEventType = Literal["APPROVED", "ESCALATED", "BLOCKED"]

MAX_NOTIFICATION_TEXT_LENGTH = 3500

_VALID_EVENT_TYPES = frozenset(("APPROVED", "ESCALATED", "BLOCKED"))
_WHITESPACE_CTRL_RE = re.compile(r"[\t\r\n]+")
_OTHER_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]+")
_MULTI_SPACE_RE = re.compile(r" {2,}")

_EVENT_HEADERS: dict[NotificationEventType, str] = {
    "APPROVED": "[APPROVED] Ready for Owner merge",
    "ESCALATED": "[ESCALATED] Exceeded 2 review rounds — Owner review required",
    "BLOCKED": "[BLOCKED] Coder/dispatch blocked — Owner attention required",
}


@dataclass(frozen=True)
class OwnerNotification:
    """Immutable event payload delivered to the Owner notifier port."""

    event_type: NotificationEventType
    task_id: str
    repository: str
    head_sha: str | None = None
    pr_url: str | None = None
    review_round: int | None = None
    dispatch_id: str | None = None
    summary: str | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.event_type not in _VALID_EVENT_TYPES:
            raise ValueError(
                f"unsupported notification event_type: {self.event_type!r}"
            )
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id must be a non-blank string")
        if not isinstance(self.repository, str) or not self.repository.strip():
            raise ValueError("repository must be a non-blank string")
        if self.review_round is not None and (
            type(self.review_round) is not int or self.review_round < 1
        ):
            raise ValueError("review_round must be a positive integer")


@dataclass(frozen=True)
class NotificationResult:
    """Outcome of a best-effort Owner notification attempt."""

    sent: bool
    skipped: bool = False
    error: str | None = None


class IOwnerNotifier(Protocol):
    """Port for delivering best-effort Owner lifecycle notifications."""

    def notify(self, notification: OwnerNotification) -> NotificationResult: ...


def sanitize_notification_text(
    value: str,
    *,
    max_length: int | None = None,
) -> str:
    """Strip control characters, normalize inline whitespace, and optionally truncate."""
    cleaned = _WHITESPACE_CTRL_RE.sub(" ", value)
    cleaned = _OTHER_CTRL_RE.sub("", cleaned)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()
    if max_length is not None and max_length > 0 and len(cleaned) > max_length:
        if max_length <= 3:
            return cleaned[:max_length]
        return f"{cleaned[: max_length - 3].rstrip()}..."
    return cleaned


def format_owner_notification_text(notification: OwnerNotification) -> str:
    """Format an OwnerNotification into concise, bounded plain text (<= 3500 chars)."""
    lines: list[str] = [
        _EVENT_HEADERS[notification.event_type],
        f"Task: {sanitize_notification_text(notification.task_id)}",
        f"Repo: {sanitize_notification_text(notification.repository)}",
    ]

    if notification.head_sha:
        head_sha = sanitize_notification_text(notification.head_sha)
        if head_sha:
            lines.append(f"HEAD: {head_sha}")

    if notification.review_round is not None:
        lines.append(f"Round: {notification.review_round}")

    if notification.dispatch_id:
        dispatch_id = sanitize_notification_text(notification.dispatch_id)
        if dispatch_id:
            lines.append(f"Dispatch: {dispatch_id}")

    if notification.pr_url:
        pr_url = sanitize_notification_text(notification.pr_url)
        if pr_url:
            lines.append(f"PR: {pr_url}")

    if notification.summary:
        summary = sanitize_notification_text(notification.summary)
        if summary:
            lines.append(f"Summary: {summary}")

    if notification.reason:
        reason = sanitize_notification_text(notification.reason)
        if reason:
            lines.append(f"Reason: {reason}")

    text = "\n".join(lines)
    if len(text) > MAX_NOTIFICATION_TEXT_LENGTH:
        text = f"{text[: MAX_NOTIFICATION_TEXT_LENGTH - 3].rstrip()}..."
    return text
