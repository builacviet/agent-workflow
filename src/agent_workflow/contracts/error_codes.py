"""Layer: Application
Responsibility: Define canonical workflow error codes, metadata catalog, and classifier.
Dependencies: Python standard library only.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class WorkflowErrorCode(StrEnum):
    """Canonical error codes persisted on agent_dispatches.error_code."""

    LOCAL_TEST_RETRY_EXHAUSTED = "LOCAL_TEST_RETRY_EXHAUSTED"
    CI_REPAIR_LIMIT_EXCEEDED = "CI_REPAIR_LIMIT_EXCEEDED"
    WORKER_RECEIPT_INVALID = "WORKER_RECEIPT_INVALID"
    WORKER_TIMEOUT = "WORKER_TIMEOUT"
    HANDOFF_ONLY_OUTPUT = "HANDOFF_ONLY_OUTPUT"
    NO_CODE_CHANGES_IN_CORRECTIVE_ROUND = "NO_CODE_CHANGES_IN_CORRECTIVE_ROUND"
    PUBLISH_TRANSIENT_FAILED = "PUBLISH_TRANSIENT_FAILED"
    PREPARE_GIT_FAILED = "PREPARE_GIT_FAILED"
    DYNAMIC_AGENT_UNKNOWN = "DYNAMIC_AGENT_UNKNOWN"
    PRE_LAUNCH_CONFIG_ERROR = "PRE_LAUNCH_CONFIG_ERROR"
    PROTECTED_PATH_DENIED = "PROTECTED_PATH_DENIED"
    ORPHAN_DISPATCH_EXPIRED = "ORPHAN_DISPATCH_EXPIRED"
    REVIEW_ROUNDS_EXHAUSTED = "REVIEW_ROUNDS_EXHAUSTED"
    UNKNOWN_ERROR = "UNKNOWN_ERROR"


@dataclass(frozen=True, slots=True)
class ErrorSpec:
    """Immutable metadata describing a canonical workflow error code."""

    code: WorkflowErrorCode
    category: str
    title: str
    description: str
    recommended_action: str


ERROR_CATALOG: Mapping[WorkflowErrorCode, ErrorSpec] = MappingProxyType(
    {
        WorkflowErrorCode.LOCAL_TEST_RETRY_EXHAUSTED: ErrorSpec(
            code=WorkflowErrorCode.LOCAL_TEST_RETRY_EXHAUSTED,
            category="test",
            title="Local test retries exhausted",
            description="Scoped local tests failed repeatedly across the allowed retry budget.",
            recommended_action="Inspect the test failure summary, fix the defect or widen scope if needed, then resume the task.",
        ),
        WorkflowErrorCode.CI_REPAIR_LIMIT_EXCEEDED: ErrorSpec(
            code=WorkflowErrorCode.CI_REPAIR_LIMIT_EXCEEDED,
            category="ci",
            title="CI repair limit exceeded",
            description="Hosted pull_request CI remained failing after the maximum repair rounds.",
            recommended_action="Inspect the failing CI jobs on the PR, resolve the root cause manually, and re-queue or resume.",
        ),
        WorkflowErrorCode.WORKER_RECEIPT_INVALID: ErrorSpec(
            code=WorkflowErrorCode.WORKER_RECEIPT_INVALID,
            category="runtime",
            title="Worker receipt invalid",
            description="The worker exited without a valid structured receipt or produced a malformed receipt.",
            recommended_action="Inspect worker stderr/diagnostics for runtime crashes or contract mismatches before retrying.",
        ),
        WorkflowErrorCode.WORKER_TIMEOUT: ErrorSpec(
            code=WorkflowErrorCode.WORKER_TIMEOUT,
            category="runtime",
            title="Worker execution timed out",
            description="The worker exceeded its dispatch deadline or phase timeout.",
            recommended_action="Check whether the task scope is too large or the runtime stalled, then split or retry.",
        ),
        WorkflowErrorCode.HANDOFF_ONLY_OUTPUT: ErrorSpec(
            code=WorkflowErrorCode.HANDOFF_ONLY_OUTPUT,
            category="scope",
            title="Handoff-only output",
            description="The worker modified only a .handoff file without making source code changes.",
            recommended_action="Verify allowed_write_paths and task instructions, then re-dispatch or resume.",
        ),
        WorkflowErrorCode.NO_CODE_CHANGES_IN_CORRECTIVE_ROUND: ErrorSpec(
            code=WorkflowErrorCode.NO_CODE_CHANGES_IN_CORRECTIVE_ROUND,
            category="scope",
            title="No code changes in corrective round",
            description="A corrective round modified only handoff notes instead of addressing review or CI findings in code.",
            recommended_action="Check review findings and allowed_write_paths so the corrective round edits the required files.",
        ),
        WorkflowErrorCode.PUBLISH_TRANSIENT_FAILED: ErrorSpec(
            code=WorkflowErrorCode.PUBLISH_TRANSIENT_FAILED,
            category="publish",
            title="Transient publish failure",
            description="Publishing the branch or Draft PR failed due to a transient Git or GitHub API error.",
            recommended_action="Reconcile remote branch/PR state first, then retry publish when GitHub is healthy.",
        ),
        WorkflowErrorCode.PREPARE_GIT_FAILED: ErrorSpec(
            code=WorkflowErrorCode.PREPARE_GIT_FAILED,
            category="prepare",
            title="Git preparation failed",
            description="Preparing the isolated workspace, branch, or base SHA failed before coding started.",
            recommended_action="Verify repository access, branch name, and base_sha, then re-dispatch.",
        ),
        WorkflowErrorCode.DYNAMIC_AGENT_UNKNOWN: ErrorSpec(
            code=WorkflowErrorCode.DYNAMIC_AGENT_UNKNOWN,
            category="config",
            title="Unknown dynamic agent",
            description="The requested agent or role routing target is not registered or enabled.",
            recommended_action="Check the agents, routing_matrix, and runtime_models configuration before resuming dispatch.",
        ),
        WorkflowErrorCode.PRE_LAUNCH_CONFIG_ERROR: ErrorSpec(
            code=WorkflowErrorCode.PRE_LAUNCH_CONFIG_ERROR,
            category="config",
            title="Pre-launch configuration error",
            description="Dispatch failed during pre-launch validation before starting the worker container.",
            recommended_action="Review configuration and environment settings reported in detail, fix them, and re-dispatch.",
        ),
        WorkflowErrorCode.PROTECTED_PATH_DENIED: ErrorSpec(
            code=WorkflowErrorCode.PROTECTED_PATH_DENIED,
            category="policy",
            title="Protected path denied",
            description="The worker attempted to modify a protected path or a path outside allowed_write_paths.",
            recommended_action="Update allowed_write_paths with Owner/TL approval if warranted, or narrow the requested change.",
        ),
        WorkflowErrorCode.ORPHAN_DISPATCH_EXPIRED: ErrorSpec(
            code=WorkflowErrorCode.ORPHAN_DISPATCH_EXPIRED,
            category="recovery",
            title="Orphan dispatch expired",
            description="An active dispatch claim expired past its grace window without a live worker.",
            recommended_action="Reconcile any partial external effects, acknowledge the dispatch, and re-queue if safe.",
        ),
        WorkflowErrorCode.REVIEW_ROUNDS_EXHAUSTED: ErrorSpec(
            code=WorkflowErrorCode.REVIEW_ROUNDS_EXHAUSTED,
            category="review",
            title="Review rounds exhausted",
            description="The task reached the maximum allowed review rounds without approval.",
            recommended_action="Escalate to Owner/TL to decide whether to close, split, or manually complete the task.",
        ),
        WorkflowErrorCode.UNKNOWN_ERROR: ErrorSpec(
            code=WorkflowErrorCode.UNKNOWN_ERROR,
            category="unknown",
            title="Unknown workflow error",
            description="The failure detail did not match any known workflow error pattern.",
            recommended_action="Inspect the raw dispatch detail and Controller logs to diagnose the failure.",
        ),
    }
)


_CLASSIFICATION_RULES: tuple[tuple[WorkflowErrorCode, tuple[str, ...]], ...] = (
    (
        WorkflowErrorCode.NO_CODE_CHANGES_IN_CORRECTIVE_ROUND,
        (
            "no_code_changes_in_corrective_round",
            "no code changes in corrective round",
            "corrective round without code changes",
        ),
    ),
    (
        WorkflowErrorCode.HANDOFF_ONLY_OUTPUT,
        (
            "handoff_only_output",
            "handoff-only",
            "handoff only",
            "modified only .handoff",
        ),
    ),
    (
        WorkflowErrorCode.LOCAL_TEST_RETRY_EXHAUSTED,
        (
            "local_test_retry_exhausted",
            "local test retry exhausted",
            "test retry exhausted",
        ),
    ),
    (
        WorkflowErrorCode.CI_REPAIR_LIMIT_EXCEEDED,
        (
            "ci_repair_limit_exceeded",
            "ci repair limit exceeded",
            "ci repair rounds exceeded",
        ),
    ),
    (
        WorkflowErrorCode.WORKER_RECEIPT_INVALID,
        (
            "worker_receipt_invalid",
            "invalid worker receipt",
            "empty worker receipt",
            "worker receipt",
            "missing receipt",
            "malformed receipt",
        ),
    ),
    (
        WorkflowErrorCode.WORKER_TIMEOUT,
        (
            "worker_timeout",
            "worker timed out",
            "timed out",
            "timeout",
            "deadline exceeded",
            "runtime deadline",
            "output budget exceeded",
        ),
    ),
    (
        WorkflowErrorCode.PROTECTED_PATH_DENIED,
        (
            "protected_path_denied",
            "protected path",
            "outside allowed_write_paths",
            "outside the allowlist",
            "allowed_write_paths denied",
            "disallowed write path",
        ),
    ),
    (
        WorkflowErrorCode.DYNAMIC_AGENT_UNKNOWN,
        (
            "dynamic_agent_unknown",
            "unknown agent",
            "unknown dynamic agent",
            "agent not found",
            "no routing entry",
        ),
    ),
    (
        WorkflowErrorCode.PREPARE_GIT_FAILED,
        (
            "prepare_git_failed",
            "stage=prepare",
            "git failed",
            "worktree",
            "clone failed",
            "checkout failed",
            "base_sha",
        ),
    ),
    (
        WorkflowErrorCode.PUBLISH_TRANSIENT_FAILED,
        (
            "publish_transient_failed",
            "transient",
            "publish failed",
            "push failed",
            "pr creation failed",
        ),
    ),
    (
        WorkflowErrorCode.ORPHAN_DISPATCH_EXPIRED,
        (
            "orphan_dispatch_expired",
            "orphan_dispatch_recovered",
            "orphan dispatch",
            "expired active",
            "lease expired",
            "dispatch expired",
        ),
    ),
    (
        WorkflowErrorCode.REVIEW_ROUNDS_EXHAUSTED,
        (
            "review_rounds_exhausted",
            "review rounds exhausted",
            "max review rounds",
            "completed_review_rounds",
        ),
    ),
    (
        WorkflowErrorCode.PRE_LAUNCH_CONFIG_ERROR,
        (
            "pre_launch_config_error",
            "pre_launch",
            "pre-launch",
            "missing config",
            "invalid config",
            "configuration error",
        ),
    ),
)


def classify_error_detail(detail: str | None) -> ErrorSpec:
    """Deterministically map a raw diagnostic detail string to an ErrorSpec."""
    if not isinstance(detail, str):
        return ERROR_CATALOG[WorkflowErrorCode.UNKNOWN_ERROR]
    normalized = " ".join(detail.lower().split())
    if not normalized:
        return ERROR_CATALOG[WorkflowErrorCode.UNKNOWN_ERROR]
    for code, patterns in _CLASSIFICATION_RULES:
        if any(pattern in normalized for pattern in patterns):
            return ERROR_CATALOG[code]
    return ERROR_CATALOG[WorkflowErrorCode.UNKNOWN_ERROR]


__all__ = [
    "ERROR_CATALOG",
    "ErrorSpec",
    "WorkflowErrorCode",
    "classify_error_detail",
]
