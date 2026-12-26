"""Layer: Application
Responsibility: Validate assignment eligibility after the dispatch claim transition.
Dependencies: Domain dispatch policy and workflow statuses.
"""

from agent_workflow.domain.dispatch.policy import (
    validate_dispatch_eligibility as _validate,
)
from agent_workflow.domain.states import WorkflowStatus


def validate_dispatch_eligibility(
    *,
    status: str,
    completed_review_rounds: int,
    claimed_round: int,
    current_head_sha: str | None,
    base_sha: str,
    claimed_input_sha: str,
) -> None:
    """Accept the status written by this active claim before domain validation."""
    validated_status = (
        WorkflowStatus.READY if status == WorkflowStatus.IN_PROGRESS else status
    )
    _validate(
        status=validated_status,
        completed_review_rounds=completed_review_rounds,
        claimed_round=claimed_round,
        current_head_sha=current_head_sha,
        base_sha=base_sha,
        claimed_input_sha=claimed_input_sha,
    )
