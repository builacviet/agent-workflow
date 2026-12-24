"""Backward-compatible re-export of Worker App credential validation."""

from agent_workflow.contracts.github_app_credentials import (
    validate_worker_app_credentials,
)

__all__ = ["validate_worker_app_credentials"]
