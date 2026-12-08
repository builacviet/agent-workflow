import asyncio
from unittest.mock import AsyncMock

import pytest

from agent_workflow.application.techlead.approval import contract_digest
from agent_workflow.application.techlead.dtos import (
    ApprovalCommand,
    BacklogTaskState,
    SnapshotCommand,
)
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.use_cases.generate_approval_snapshot import (
    GenerateApprovalSnapshotUseCase,
)

PAGE = "430f9201-4abd-8169-b7b1-c56b560498c9"
BLOCK = "10000000-0000-4000-8000-000000000001"
BASE = "19acc287ffd3b98f3f8f040870750ddc30ae0ffa"


def test_generate_approval_snapshot_returns_pinned_snapshot():
    blocks = (
        {
            "id": BLOCK,
            "type": "paragraph",
            "has_children": False,
            "paragraph": {
                "rich_text": [
                    {
                        "plain_text": (
                            f"Repository: builacviet/agent-dev-commander\n"
                            f"BASE: {BASE}\nBranch: codex/lean-03"
                        )
                    }
                ]
            },
        },
    )
    digest = contract_digest(blocks)
    port = AsyncMock()
    port.read_task.return_value = BacklogTaskState(
        page_id=PAGE,
        url="https://www.notion.so/test",
        task_id="LEAN-03",
        status="In Progress",
        owner_gate="Approved",
        archived=False,
        blocks=blocks,
    )
    snapshot = asyncio.run(
        GenerateApprovalSnapshotUseCase(port).execute(
            SnapshotCommand(
                page_id=PAGE,
                task_id="LEAN-03",
                approval=ApprovalCommand(
                    approved_revision=digest,
                    base=BASE,
                    branch="codex/lean-03",
                    model="gpt-5.4",
                    effort="medium",
                    network=False,
                ),
            )
        )
    )
    assert snapshot.task == "LEAN-03"
    assert snapshot.page == PAGE
    assert snapshot.revision == digest
    assert snapshot.base == BASE
    assert snapshot.approved_intent.network == "false"


def test_invalid_snapshot_command_never_calls_port():
    port = AsyncMock()
    with pytest.raises(TechLeadError):
        asyncio.run(
            GenerateApprovalSnapshotUseCase(port).execute(
                SnapshotCommand(
                    page_id="bad-id",
                    task_id="LEAN-03",
                    approval=ApprovalCommand(
                        approved_revision="a" * 64,
                        base=BASE,
                        branch="codex/lean-03",
                        model="gpt-5.4",
                        effort="medium",
                        network=False,
                    ),
                )
            )
        )
    port.read_task.assert_not_awaited()
