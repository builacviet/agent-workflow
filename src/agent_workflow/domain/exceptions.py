"""Backward-compatible re-export of backend-independent domain errors."""

from agent_workflow.contracts.exceptions import BusinessRuleError, DomainError

__all__ = ["BusinessRuleError", "DomainError"]
