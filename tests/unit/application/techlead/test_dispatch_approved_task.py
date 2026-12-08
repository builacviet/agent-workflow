import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

from agent_workflow.application.techlead.approval import contract_digest
from agent_workflow.application.techlead.dtos import (
    ApprovalCommand,
    BacklogTaskState,
    DispatchOutcome,
)
from agent_workflow.application.techlead.use_cases.dispatch_approved_task import (
    UNVERIFIED,
    DispatchApprovedTaskUseCase,
)
from agent_workflow.infrastructure.techlead.commander_dispatch import (
    InProcessDispatchLedger,
    UnactivatedCommanderDispatch,
)

PAGE = "430f9201-4abd-8169-b7b1-c56b560498c9"
BLOCK = "10000000-0000-4000-8000-000000000001"
BASE = "19acc287ffd3b98f3f8f040870750ddc30ae0ffa"


def _state_and_approval():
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
    state = BacklogTaskState(
        page_id=PAGE,
        url="https://www.notion.so/test",
        task_id="LEAN-03",
        status="In Progress",
        owner_gate="Approved",
        archived=False,
        blocks=blocks,
    )
    approval = ApprovalCommand(
        approved_revision=digest,
        base=BASE,
        branch="codex/lean-03",
        model="gpt-5.4",
        effort="medium",
        network=False,
    )
    return state, approval


def test_dispatch_approved_task_succeeds_and_blocks_duplicate_attempt():
    state, approval = _state_and_approval()
    commander = AsyncMock()
    commander.start.return_value = DispatchOutcome("running", invocation="run-000007")
    ledger = InProcessDispatchLedger()
    use_case = DispatchApprovedTaskUseCase(commander, ledger)

    first = asyncio.run(use_case.execute(state, "LEAN-03", approval))
    assert first == DispatchOutcome("running", invocation="run-000007")
    commander.start.assert_awaited_once()

    second = asyncio.run(use_case.execute(state, "LEAN-03", approval))
    assert second.status == "reconcile_required"
    assert second.invocation == "run-000007"
    commander.start.assert_awaited_once()


def test_dispatch_rejects_unapproved_or_wrong_status_without_calling_commander():
    state, approval = _state_and_approval()
    commander = AsyncMock()
    use_case = DispatchApprovedTaskUseCase(commander, InProcessDispatchLedger())

    for bad_state in (
        replace(state, owner_gate="Pending"),
        replace(state, status="Backlog"),
    ):
        outcome = asyncio.run(use_case.execute(bad_state, "LEAN-03", approval))
        assert outcome.status == "refused"
    commander.start.assert_not_awaited()


def test_dispatch_unavailable_releases_ledger():
    state, approval = _state_and_approval()
    use_case = DispatchApprovedTaskUseCase(
        UnactivatedCommanderDispatch(), InProcessDispatchLedger()
    )
    assert (
        asyncio.run(use_case.execute(state, "LEAN-03", approval)).status
        == "unavailable"
    )
    assert (
        asyncio.run(use_case.execute(state, "LEAN-03", approval)).status
        == "unavailable"
    )


def test_dispatch_sanitizes_adapter_exception_and_control_chars():
    state, approval = _state_and_approval()
    commander = AsyncMock()
    commander.start.side_effect = RuntimeError("secret-token")
    outcome = asyncio.run(
        DispatchApprovedTaskUseCase(commander, InProcessDispatchLedger()).execute(
            state, "LEAN-03", approval
        )
    )
    assert outcome == DispatchOutcome("reconcile_required", error=UNVERIFIED)

    dirty = AsyncMock()
    dirty.start.return_value = DispatchOutcome("refused", error="bad\nsecret")
    sanitized = asyncio.run(
        DispatchApprovedTaskUseCase(dirty, InProcessDispatchLedger()).execute(
            state, "LEAN-03", approval
        )
    )
    assert sanitized == DispatchOutcome("reconcile_required", error=UNVERIFIED)
