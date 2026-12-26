"""Layer: Application
Responsibility: Share canonical workflow and dispatch status values across processes.
Dependencies: Python standard library only.
"""

from __future__ import annotations

from enum import StrEnum


class WorkflowStatus(StrEnum):
    DRAFT = "DRAFT"
    QUEUED = "QUEUED"
    READY = "READY"
    IN_PROGRESS = "IN_PROGRESS"
    BLOCKED = "BLOCKED"
    READY_IN_REVIEW = "READY_IN_REVIEW"
    IN_REVIEW = "IN_REVIEW"
    CHANGES_REQUESTED = "CHANGES_REQUESTED"
    APPROVED = "APPROVED"
    ESCALATED = "ESCALATED"
    MERGED = "MERGED"
    CANCELLED = "CANCELLED"


class DispatchStatus(StrEnum):
    ACTIVE = "ACTIVE"
    BLOCKED = "BLOCKED"
    PRE_PUBLISH_BLOCKED = "PRE_PUBLISH_BLOCKED"
    DONE = "DONE"
    ACKNOWLEDGED = "ACKNOWLEDGED"
