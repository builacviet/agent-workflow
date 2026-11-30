"""Layer: Application
Responsibility: Validate Tech Lead commands and identifiers.
Dependencies: Standard library and Tech Lead application contracts.
"""

import re
from uuid import UUID

from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.types import GitHubRepository, ReviewEvent


def validate_github_repository(repository: str) -> GitHubRepository:
    if repository == "builacviet/agent-workflow":
        return "builacviet/agent-workflow"
    if repository == "builacviet/agent-dev-commander":
        return "builacviet/agent-dev-commander"
    raise ValueError("Invalid Tech Lead GitHub repository")


def validate_pr_number(value: int) -> None:
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise TechLeadError("Invalid GitHub pull request number")


def valid_sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def validate_sha(value: str) -> None:
    if not valid_sha(value):
        raise TechLeadError("Invalid GitHub HEAD SHA")


def validate_event(value: ReviewEvent) -> None:
    if not isinstance(value, str) or value not in (
        "COMMENT",
        "APPROVE",
        "REQUEST_CHANGES",
    ):
        raise TechLeadError("Invalid GitHub review event")


def validate_body(body: str) -> None:
    if not isinstance(body, str) or not 1 <= len(body) <= 2000 or not body.strip():
        raise TechLeadError("Comment body must contain 1–2000 characters")
    try:
        body.encode("utf-8")
    except UnicodeError:
        raise TechLeadError("Invalid comment body encoding") from None
    if any(ord(char) < 32 and char not in "\r\n\t" for char in body):
        raise TechLeadError("Invalid comment body characters")


def notion_uuid(value: object) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})",
        value,
    ):
        return None
    parsed = UUID(value)
    return str(parsed) if parsed.int else None


def validate_page_id(value: str) -> str:
    normalized = notion_uuid(value)
    if normalized is None:
        raise TechLeadError("Invalid Notion page ID")
    return normalized
