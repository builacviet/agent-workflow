"""Backward-compatible re-export of workflow repository identity and SHA validation."""

from agent_workflow.contracts.workflow_identity import REPOSITORY, validate_sha

__all__ = ["REPOSITORY", "validate_sha"]
