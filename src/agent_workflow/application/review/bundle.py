"""Layer: Application
Responsibility: Define immutable Review Evidence Bundle DTOs, verdict payloads, and ports.
Dependencies: Python standard library, Application review/runtime DTOs, and Domain validation.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from agent_workflow.application.review.dtos import PreviousReview
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.dtos import RuntimeSpec

DEFAULT_MAX_DIFF_CHARS = 160_000


@dataclass(frozen=True)
class CiDigest:
    """Bounded exact-HEAD CI summary with no raw passing logs."""

    verdict: str
    tested_sha: str
    check_name: str | None = None
    workflow_run_id: int | None = None
    run_attempt: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "verdict": self.verdict,
            "tested_sha": self.tested_sha,
            "check_name": self.check_name,
            "workflow_run_id": self.workflow_run_id,
            "run_attempt": self.run_attempt,
        }


@dataclass(frozen=True)
class DeterministicChecks:
    """Zero-token deterministic checks computed in Python for exact HEAD."""

    changed_files: tuple[str, ...]
    scope_violations: tuple[str, ...]
    protected_paths_touched: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "changed_files": list(self.changed_files),
            "scope_violations": list(self.scope_violations),
            "protected_paths_touched": list(self.protected_paths_touched),
        }


@dataclass(frozen=True)
class ReviewBundleDiff:
    """Bounded commit-pinned Git diff for the active review round."""

    base_sha: str
    head_sha: str
    incremental: bool
    content: str
    truncated: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "base_sha": self.base_sha,
            "head_sha": self.head_sha,
            "incremental": self.incremental,
            "content": self.content,
            "truncated": self.truncated,
        }


def _serialize_previous_review(review: PreviousReview) -> dict[str, object]:
    return {
        "review_id": review.review_id,
        "round_number": review.round_number,
        "base_sha": review.base_sha,
        "reviewed_head_sha": review.reviewed_head_sha,
        "verdict": review.verdict.value,
        "summary": review.summary,
        "prior_resolutions": dict(review.prior_resolutions),
        "findings": [
            {
                "finding_id": finding.finding_id,
                "severity": finding.severity,
                "acceptance_criterion": finding.acceptance_criterion,
                "file_path": finding.file_path,
                "line": finding.line,
                "description": finding.description,
                "suggested_correction": finding.suggested_correction,
                "required_verification": finding.required_verification,
            }
            for finding in review.findings
        ],
    }


@dataclass(frozen=True)
class ReviewBundleTask:
    task_id: str
    title: str
    repository: str
    branch: str
    base_sha: str
    current_head_sha: str
    acceptance_criteria: tuple[str, ...]
    definition_of_done: str
    allowed_write_paths: tuple[str, ...]
    review_round: int
    rounds_remaining: int
    previous_reviewed_sha: str | None
    previous_reviews: tuple[PreviousReview, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "repository": self.repository,
            "branch": self.branch,
            "base_sha": self.base_sha,
            "current_head_sha": self.current_head_sha,
            "acceptance_criteria": list(self.acceptance_criteria),
            "definition_of_done": self.definition_of_done,
            "allowed_write_paths": list(self.allowed_write_paths),
            "review_round": self.review_round,
            "rounds_remaining": self.rounds_remaining,
            "previous_reviewed_sha": self.previous_reviewed_sha,
            "previous_reviews": [
                _serialize_previous_review(review) for review in self.previous_reviews
            ],
        }


AUTHORIZATION_EVIDENCE_SOURCE = "task_db"


@dataclass(frozen=True)
class AuthorizationEvidence:
    """Read-only protected-path authorization sourced strictly from the Task DB record.

    Fail-closed default: no approval, no approved paths, every touched protected
    path is unapproved. Never derived from handoff text, PR comments, or diffs.
    """

    allow_protected_paths: bool = False
    approved_protected_paths: tuple[str, ...] = ()
    authorized_at: float | None = None
    unapproved_protected_paths_touched: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "source": AUTHORIZATION_EVIDENCE_SOURCE,
            "allow_protected_paths": self.allow_protected_paths,
            "approved_protected_paths": list(self.approved_protected_paths),
            "authorized_at": self.authorized_at,
            "unapproved_protected_paths_touched": list(
                self.unapproved_protected_paths_touched
            ),
        }


@dataclass(frozen=True)
class ReviewBundle:
    task: ReviewBundleTask
    deterministic_checks: DeterministicChecks
    ci_digest: CiDigest | None
    diff: ReviewBundleDiff
    authorization_evidence: AuthorizationEvidence = field(
        default_factory=AuthorizationEvidence
    )

    def to_dict(self) -> dict[str, object]:
        return {
            "task": self.task.to_dict(),
            "deterministic_checks": self.deterministic_checks.to_dict(),
            "ci_digest": None if self.ci_digest is None else self.ci_digest.to_dict(),
            "diff": self.diff.to_dict(),
            "authorization_evidence": self.authorization_evidence.to_dict(),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=2, allow_nan=False)


@dataclass(frozen=True)
class StagedReviewBundle:
    attempt_id: str
    bundle_path: Path
    bundle: ReviewBundle


@dataclass(frozen=True)
class ReviewExecutionRequest:
    attempt_id: str
    task_id: str
    reviewed_head_sha: str
    review_round: int
    bundle_path: Path
    runtime_spec: RuntimeSpec
    instructions: str | None = None


@dataclass(frozen=True)
class ReviewVerdictPayload:
    """Raw structured verdict returned by a reviewer runtime before strict validation."""

    verdict: object
    summary: object
    findings: object
    prior_resolutions: object
    blocking_count: object = 0
    actual_effort: str | None = None
    verification_evidence: str | None = None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> ReviewVerdictPayload:
        actual = raw.get("actual_effort")
        evidence = raw.get("verification_evidence")
        return cls(
            verdict=raw.get("verdict"),
            summary=raw.get("summary"),
            findings=raw.get("findings"),
            prior_resolutions=raw.get("prior_resolutions"),
            blocking_count=raw.get("blocking_count", 0),
            actual_effort=actual if isinstance(actual, str) else None,
            verification_evidence=evidence if isinstance(evidence, str) else None,
        )


class ICiDigestReader(Protocol):
    def read(self, task_id: str, head_sha: str) -> CiDigest | None:
        """Read persisted exact-HEAD CI summary for a task without raw logs."""
        ...


class IReviewBundleBuilder(Protocol):
    def build_and_stage(
        self,
        *,
        attempt_id: str,
        context: GetReviewContextOutput,
        head_sha: str,
        review_round: int,
    ) -> StagedReviewBundle:
        """Build deterministic review evidence and stage review_bundle.json under scratch."""
        ...


class IReviewExecutor(Protocol):
    def execute(self, request: ReviewExecutionRequest) -> ReviewVerdictPayload:
        """Execute an ephemeral read-only reviewer against a staged bundle."""
        ...
