"""Layer: Application
Responsibility: Validate Tech Lead commands and identifiers.
Dependencies: Standard library and Tech Lead application contracts.
"""

import re
from typing import get_args
from uuid import UUID

from agent_workflow.application.techlead.dtos import (
    ApprovalCommand,
    ContractBlock,
    TaskFields,
)
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.types import (
    CodexEffort,
    ContractBlockType,
    GitHubRepository,
    QcPolicy,
    ReviewEvent,
    TaskMilestone,
    TaskPriority,
    TaskStatus,
)

MAX_CONTRACT_BLOCKS = 90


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


def validate_task_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value
    ):
        raise TechLeadError("Invalid task ID")
    return value


def validate_revision(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise TechLeadError("Invalid contract revision")
    return value


def _text(value: object, limit: int, message: str) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= limit
        or not value.strip()
        or any(ord(char) < 32 and char not in "\r\n\t" for char in value)
    ):
        raise TechLeadError(message)
    return value


def _choice(value: object, allowed: object, message: str) -> None:
    if value is not None and (
        not isinstance(value, str) or value not in get_args(allowed)
    ):
        raise TechLeadError(message)


def validate_task_fields(fields: TaskFields) -> TaskFields:
    if type(fields) is not TaskFields:
        raise TechLeadError("Invalid task fields")
    if fields.title is not None:
        _text(fields.title, 300, "Task title must contain 1-300 characters")
    if fields.depends_on is not None and fields.depends_on != "":
        _text(fields.depends_on, 300, "Depends On must contain 0-300 characters")
    _choice(fields.status, TaskStatus, "Invalid task status")
    _choice(fields.priority, TaskPriority, "Invalid task priority")
    _choice(fields.milestone, TaskMilestone, "Invalid task milestone")
    _choice(fields.qc_policy, QcPolicy, "Invalid QC policy")
    return fields


def validate_contract(contract: object) -> tuple[ContractBlock, ...]:
    if (
        not isinstance(contract, tuple)
        or not 1 <= len(contract) <= MAX_CONTRACT_BLOCKS
        or any(type(block) is not ContractBlock for block in contract)
    ):
        raise TechLeadError(f"Contract must contain 1-{MAX_CONTRACT_BLOCKS} blocks")
    for block in contract:
        _choice(block.type, ContractBlockType, "Invalid contract block type")
        _text(block.text, 2000, "Contract block text must contain 1-2000 characters")
    return contract


def validate_approval(approval: ApprovalCommand) -> ApprovalCommand:
    if type(approval) is not ApprovalCommand:
        raise TechLeadError("Explicit approval required")
    validate_revision(approval.approved_revision)
    if not valid_sha(approval.base):
        raise TechLeadError("Invalid approved BASE")
    if (
        not isinstance(approval.branch, str)
        or not re.fullmatch(r"codex/[A-Za-z0-9._/-]{1,100}", approval.branch)
        or ".." in approval.branch
        or approval.branch.endswith(("/", ".lock"))
    ):
        raise TechLeadError("Invalid approved branch")
    if not isinstance(approval.model, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", approval.model
    ):
        raise TechLeadError("Invalid approved model")
    _choice(approval.effort, CodexEffort, "Invalid approved effort")
    if approval.effort is None or type(approval.network) is not bool:
        raise TechLeadError("Invalid approved intent")
    try:
        validate_github_repository(approval.repository)
    except ValueError:
        raise TechLeadError("Invalid approved repository") from None
    return approval
