import asyncio
from unittest.mock import AsyncMock

import pytest

from agent_workflow.application.techlead.dtos import (
    BacklogTaskRef,
    BacklogTaskState,
    ContractBlock,
    CreateTaskCommand,
    TaskFields,
)
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.use_cases.create_backlog_task import (
    CreateBacklogTaskUseCase,
)
from agent_workflow.application.techlead.use_cases.dispatch_approved_task import (
    DispatchApprovedTaskUseCase,
)
from agent_workflow.infrastructure.techlead.commander_dispatch import (
    InProcessDispatchLedger,
    InProcessTaskGuard,
    UnactivatedCommanderDispatch,
)

PAGE = "430f9201-4abd-8169-b7b1-c56b560498c9"
BLOCK = "10000000-0000-4000-8000-000000000001"


def _use_case(port):
    return CreateBacklogTaskUseCase(
        backlog=port,
        guard=InProcessTaskGuard(),
        dispatch=DispatchApprovedTaskUseCase(
            UnactivatedCommanderDispatch(), InProcessDispatchLedger()
        ),
    )


def test_create_backlog_task_validates_and_creates_pending():
    port = AsyncMock()
    port.find_tasks.return_value = ()
    port.create_task.return_value = BacklogTaskRef(
        PAGE, "https://www.notion.so/test", "LEAN-03"
    )
    port.read_task.return_value = BacklogTaskState(
        page_id=PAGE,
        url="https://www.notion.so/test",
        task_id="LEAN-03",
        status="Backlog",
        owner_gate="Pending",
        archived=False,
        blocks=(
            {
                "id": BLOCK,
                "type": "paragraph",
                "has_children": False,
                "paragraph": {"rich_text": [{"plain_text": "Scope"}]},
            },
        ),
    )
    result = asyncio.run(
        _use_case(port).execute(
            CreateTaskCommand(
                task_id="LEAN-03",
                fields=TaskFields(title="Task title"),
                contract=(ContractBlock("paragraph", "Scope"),),
            )
        )
    )
    assert result.created is True
    assert result.owner_gate == "Pending"
    assert result.dispatch is None
    port.create_task.assert_awaited_once()


@pytest.mark.parametrize(
    "task_id,title",
    [("", "Title"), ("bad/id", "Title"), ("LEAN-03", None), ("LEAN-03", "   ")],
)
def test_invalid_create_never_calls_port(task_id, title):
    port = AsyncMock()
    with pytest.raises(TechLeadError):
        asyncio.run(
            _use_case(port).execute(
                CreateTaskCommand(
                    task_id=task_id,
                    fields=TaskFields(title=title),
                    contract=(ContractBlock("paragraph", "Scope"),),
                )
            )
        )
    port.find_tasks.assert_not_awaited()
    port.create_task.assert_not_awaited()
