import asyncio
from unittest.mock import AsyncMock

import pytest

from agent_workflow.application.techlead.approval import contract_digest
from agent_workflow.application.techlead.dtos import (
    BacklogTaskState,
    TaskFields,
    UpdateTaskCommand,
)
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.use_cases.dispatch_approved_task import (
    DispatchApprovedTaskUseCase,
)
from agent_workflow.application.techlead.use_cases.update_backlog_task import (
    UpdateBacklogTaskUseCase,
)
from agent_workflow.infrastructure.techlead.commander_dispatch import (
    InProcessDispatchLedger,
    InProcessTaskGuard,
    UnactivatedCommanderDispatch,
)

PAGE = "430f9201-4abd-8169-b7b1-c56b560498c9"
BLOCK = "10000000-0000-4000-8000-000000000001"


def _use_case(port):
    return UpdateBacklogTaskUseCase(
        backlog=port,
        guard=InProcessTaskGuard(),
        dispatch=DispatchApprovedTaskUseCase(
            UnactivatedCommanderDispatch(), InProcessDispatchLedger()
        ),
    )


def test_update_backlog_task_patches_only_supplied_fields():
    blocks = (
        {
            "id": BLOCK,
            "type": "paragraph",
            "has_children": False,
            "paragraph": {"rich_text": [{"plain_text": "Scope"}]},
        },
    )
    digest = contract_digest(blocks)
    port = AsyncMock()
    port.read_task.side_effect = [
        BacklogTaskState(
            PAGE,
            "https://www.notion.so/test",
            "LEAN-03",
            "Backlog",
            "Approved",
            False,
            blocks,
        ),
        BacklogTaskState(
            PAGE,
            "https://www.notion.so/test",
            "LEAN-03",
            "In Progress",
            "Approved",
            False,
            blocks,
        ),
    ]
    result = asyncio.run(
        _use_case(port).execute(
            UpdateTaskCommand(
                page_id=PAGE,
                task_id="LEAN-03",
                expected_revision=digest,
                fields=TaskFields(status="In Progress"),
            )
        )
    )
    assert result.status == "In Progress"
    assert result.owner_gate == "Approved"
    port.update_properties.assert_awaited_once_with(
        PAGE, TaskFields(status="In Progress"), None
    )
    port.replace_contract.assert_not_awaited()


@pytest.mark.parametrize(
    "page_id,revision",
    [("not-a-uuid", "a" * 64), (PAGE, "short")],
)
def test_invalid_update_never_calls_port(page_id, revision):
    port = AsyncMock()
    with pytest.raises(TechLeadError):
        asyncio.run(
            _use_case(port).execute(
                UpdateTaskCommand(
                    page_id=page_id,
                    task_id="LEAN-03",
                    expected_revision=revision,
                )
            )
        )
    port.read_task.assert_not_awaited()
