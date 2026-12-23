"""Shared contracts for trusted CI evidence and signed inbox notifications."""

import re
from dataclasses import asdict, dataclass
from typing import Literal, Protocol

from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import CiVerdict

Verdict = Literal["SUCCESS", "FAILURE", "BLOCKED"]

REQUIRED_CI_WORKFLOW_NAME = "V1 CI"
REQUIRED_CI_JOBS: tuple[str, ...] = (
    "Python tests",
    "PostgreSQL Alembic migration",
    "PostgreSQL dev Compose smoke",
    "Frontend build & typecheck",
)
REQUIRED_CI_JOB_SET: frozenset[str] = frozenset(REQUIRED_CI_JOBS)
REQUIRED_CI_CHECK_NAMES: frozenset[str] = REQUIRED_CI_JOB_SET | frozenset(
    {REQUIRED_CI_WORKFLOW_NAME}
)


@dataclass(frozen=True, slots=True)
class CiEvidence:
    task_id: str
    repository: str
    installation_id: int
    pr_number: int
    expected_head_sha: str
    observed_head_sha: str | None
    tested_sha: str | None
    check_name: str
    check_app_slug: str
    verdict: Verdict
    reason: str
    check_run_id: int | None
    workflow_run_id: int | None
    run_attempt: int | None
    completed_at: str | None
    observed_at: str

    def as_dict(self) -> dict:
        """Serialize the immutable observation, never an authorization token."""
        return asdict(self)


@dataclass(frozen=True, slots=True)
class PrClosureTarget:
    task_id: str
    pr_number: int
    head_sha: str
    branch: str


@dataclass(frozen=True, slots=True)
class WebhookNotification:
    delivery_id: str
    event: str
    action: str
    repository: str
    installation_id: int
    subject_id: int
    head_sha: str


class ControllerCiStore(Protocol):
    """Persistence contract for the trusted Controller's CI state."""

    def track(self, task_id: str, pr_number: int, head_sha: str) -> None: ...

    def tracked(self, limit: int = 32) -> list[dict]: ...

    def previous_failure(self, task_id: str, head_sha: str) -> bool: ...

    def record(self, evidence: CiEvidence) -> None: ...

    def approved(self, task_id: str, head_sha: str) -> bool: ...

    def pending_events(self, limit: int = 20) -> list[WebhookNotification]: ...

    def mark_processed(self, delivery_id: str) -> None: ...


def validate_evidence(evidence: CiEvidence) -> None:
    """Validate the durable ledger's trust and exact-HEAD requirements."""
    if type(evidence) is not CiEvidence:
        raise BusinessRuleError("untrusted CI evidence type")
    if (
        evidence.check_name not in REQUIRED_CI_CHECK_NAMES
        or evidence.check_app_slug != "github-actions"
        or type(evidence.installation_id) is not int
        or evidence.installation_id <= 0
    ):
        raise BusinessRuleError("CI evidence source is not authorized")
    if evidence.verdict not in tuple(CiVerdict):
        raise BusinessRuleError("invalid CI verdict")
    terminal_reasons = {
        CiVerdict.SUCCESS: "REQUIRED_CHECK_PASSED",
        CiVerdict.FAILURE: "REQUIRED_CHECK_FAILED",
    }
    if evidence.verdict in terminal_reasons and (
        evidence.reason != terminal_reasons[evidence.verdict]
        or evidence.observed_head_sha != evidence.expected_head_sha
        or evidence.tested_sha != evidence.expected_head_sha
        or type(evidence.check_run_id) is not int
        or evidence.check_run_id <= 0
        or type(evidence.workflow_run_id) is not int
        or evidence.workflow_run_id <= 0
        or type(evidence.run_attempt) is not int
        or evidence.run_attempt <= 0
        or not isinstance(evidence.completed_at, str)
        or not evidence.completed_at
    ):
        raise BusinessRuleError(
            f"CI {evidence.verdict.lower()} lacks exact-HEAD trusted evidence"
        )


def validate_delivery_id(delivery_id: str) -> None:
    if not isinstance(delivery_id, str) or not re.fullmatch(
        r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", delivery_id
    ):
        raise BusinessRuleError("invalid webhook delivery identity")
