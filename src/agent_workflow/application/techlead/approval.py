"""Layer: Application
Responsibility: Canonical contract digest and deterministic LEAN-01 approval snapshots.
Dependencies: Standard library and Tech Lead application contracts.
"""

import hashlib
import json
import re
from dataclasses import asdict

from agent_workflow.application.techlead.dtos import (
    ApprovalCommand,
    ApprovalSnapshot,
    ApprovedIntent,
    BacklogTaskState,
    ContractBlock,
)
from agent_workflow.application.techlead.exceptions import TechLeadError

COMMANDER_REPOSITORY = "builacviet/agent-dev-commander"
APPROVED_GATE = "Approved"
PENDING_GATE = "Pending"
DISPATCH_STATUS = "In Progress"
_MAX_DEPTH = 4


def _current_contract(blocks: object, depth: int = 0) -> list[dict]:
    """Mirror Commander's projection: drop separate child pages, keep nesting."""
    if depth > _MAX_DEPTH:
        raise TechLeadError("Contract nesting limit exceeded")
    if not isinstance(blocks, (list, tuple)):
        raise TechLeadError("Unexpected contract blocks")
    result = []
    for value in blocks:
        if not isinstance(value, dict) or not isinstance(value.get("type"), str):
            raise TechLeadError("Unexpected contract blocks")
        block = value.copy()
        if block["type"] == "child_page":
            continue
        if "children" in block:
            block["children"] = _current_contract(block["children"], depth + 1)
        result.append(block)
    return result


def contract_digest(blocks: object) -> str:
    """Byte-compatible with Commander ``contract_digest`` (LEAN-01/02).

    The input must be the complete raw Notion block tree (API 2022-06-28) where
    each non-``child_page`` block with children carries a ``children`` list.
    """
    return hashlib.sha256(
        json.dumps(
            _current_contract(blocks),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()


def contract_parents(blocks: object) -> tuple[str, ...]:
    """Nested block IDs Commander must be allowed to read, in canonical order."""
    found: set[str] = set()

    def walk(items: list[dict]) -> None:
        for block in items:
            if "children" in block:
                identity = block.get("id")
                if not isinstance(identity, str):
                    raise TechLeadError("Unexpected contract blocks")
                found.add(identity)
                walk(block["children"])

    walk(_current_contract(blocks))
    return tuple(sorted(found))


def _block_text(block: dict) -> str:
    payload = block.get(block["type"])
    rich = payload.get("rich_text") if isinstance(payload, dict) else None
    if not isinstance(rich, list):
        return ""
    return "".join(
        item["plain_text"]
        for item in rich
        if isinstance(item, dict) and isinstance(item.get("plain_text"), str)
    )


def contract_text(blocks: object) -> tuple[str, ...]:
    lines: list[str] = []

    def walk(items: list[dict]) -> None:
        for block in items:
            lines.append(_block_text(block))
            if "children" in block:
                walk(block["children"])

    walk(_current_contract(blocks))
    return tuple(lines)


def contract_projection(blocks: object) -> tuple[tuple[str, str, bool], ...]:
    """Editable top-level content used to recognize an already applied write."""
    return tuple(
        (block["type"], _block_text(block), "children" in block)
        for block in _current_contract(blocks)
    )


def desired_projection(
    contract: tuple[ContractBlock, ...],
) -> tuple[tuple[str, str, bool], ...]:
    return tuple((block.type, block.text, False) for block in contract)


def removable_blocks(blocks: object) -> tuple[str, ...]:
    """Top-level contract blocks; separate child pages (history) are preserved."""
    result = []
    for block in _current_contract(blocks):
        identity = block.get("id")
        if not isinstance(identity, str):
            raise TechLeadError("Unexpected contract blocks")
        result.append(identity)
    return tuple(result)


def _labeled(lines: tuple[str, ...], label: str, pattern: str) -> set[str]:
    expression = re.compile(
        rf"(?<![A-Za-z])(?i:{label}):\s*(?:`({pattern})`|({pattern}))(?![A-Za-z0-9_/-])"
    )
    return {
        match.group(1) or match.group(2)
        for line in lines
        for match in expression.finditer(line)
    }


def build_snapshot(
    state: BacklogTaskState, task_id: str, approval: ApprovalCommand
) -> ApprovalSnapshot:
    """Bind an explicit Owner-approved pin to the exact live contract.

    The Owner Gate is necessary but never sufficient: approval is the explicit
    ``approved_revision`` pin, which must equal the complete live digest, so
    any later contract change invalidates it and requires a new approval.
    """
    if approval.repository != COMMANDER_REPOSITORY:
        raise TechLeadError("Approval snapshots support only the Commander repository")
    if state.task_id != task_id:
        raise TechLeadError("Task ID does not match the backlog page")
    if state.archived:
        raise TechLeadError("Archived task cannot be approved")
    if state.status != DISPATCH_STATUS:
        raise TechLeadError("Task status is not eligible for approval snapshot")
    if state.owner_gate != APPROVED_GATE:
        raise TechLeadError("Owner approval is not recorded for this task")
    if contract_digest(state.blocks) != approval.approved_revision:
        raise TechLeadError("Approval is stale: contract revision changed")
    lines = contract_text(state.blocks)
    repositories = _labeled(
        lines, "Repository", r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]*[A-Za-z0-9_-]"
    )
    if repositories != {approval.repository}:
        raise TechLeadError("Approved repository does not match the contract")
    bases = _labeled(lines, "BASE", "[0-9a-f]{40}")
    if bases != {approval.base}:
        raise TechLeadError("Approved BASE does not match the contract")
    branches = _labeled(lines, "Branch", r"codex/[A-Za-z0-9._/-]*[A-Za-z0-9_-]")
    if branches != {approval.branch}:
        raise TechLeadError("Approved branch does not match the contract")
    intent = ApprovedIntent(
        task=task_id,
        repository=approval.repository,
        base=approval.base,
        branch=approval.branch,
        model=approval.model,
        effort=approval.effort,
        network="true" if approval.network else "false",
        reviewer="auto_review",
        operation="start",
    )
    return ApprovalSnapshot(
        task=task_id,
        page=state.page_id,
        revision=approval.approved_revision,
        base=approval.base,
        approved_intent=intent,
        approved_blocks=contract_parents(state.blocks),
    )


def snapshot_document(snapshot: ApprovalSnapshot) -> dict:
    """The exact JSON object accepted by Commander ``read_operator_inputs``."""
    document = asdict(snapshot)
    document["approved_blocks"] = list(snapshot.approved_blocks)
    return document


def dispatch_key(snapshot: ApprovalSnapshot) -> str:
    """One start attempt per approved task contract, whatever intent is supplied."""
    return ":".join((snapshot.task, snapshot.page, snapshot.revision, snapshot.base))
