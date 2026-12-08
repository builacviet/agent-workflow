"""Layer: Application
Responsibility: Dispatch an explicitly approved task once through the Commander port.
Dependencies: Standard library and Tech Lead application contracts.
"""

from agent_workflow.application.techlead.approval import (
    COMMANDER_REPOSITORY,
    DISPATCH_STATUS,
    build_snapshot,
    dispatch_key,
)
from agent_workflow.application.techlead.dtos import (
    ApprovalCommand,
    BacklogTaskState,
    DispatchOutcome,
)
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.ports import (
    ICommanderDispatch,
    IDispatchLedger,
)
from agent_workflow.application.techlead.validators import validate_approval

UNVERIFIED = "Dispatch outcome unverified; reconcile before retrying"
_TERMINAL = ("starting", "running", "stopped", "refused")


def _safe_text(value: object, limit: int) -> bool:
    return value is None or (
        isinstance(value, str)
        and 1 <= len(value) <= limit
        and all(ord(char) >= 32 for char in value)
    )


class DispatchApprovedTaskUseCase:
    """Never retries: any attempt that may have had effects blocks a new one."""

    def __init__(self, commander: ICommanderDispatch, ledger: IDispatchLedger) -> None:
        self._commander = commander
        self._ledger = ledger

    async def execute(
        self, state: BacklogTaskState, task_id: str, approval: ApprovalCommand
    ) -> DispatchOutcome:
        try:
            approval = validate_approval(approval)
            if approval.repository != COMMANDER_REPOSITORY:
                raise TechLeadError("Dispatch supports only the Commander repository")
            if state.status != DISPATCH_STATUS:
                raise TechLeadError("Task status is not eligible for dispatch")
            snapshot = build_snapshot(state, task_id, approval)
        except TechLeadError as exc:
            return DispatchOutcome("refused", error=str(exc))
        key = dispatch_key(snapshot)
        prior = self._ledger.claim(key)
        if prior is not None:
            return DispatchOutcome(
                "reconcile_required",
                prior.invocation,
                "A dispatch attempt already exists for this approval; reconcile first",
            )
        try:
            outcome = await self._commander.start(snapshot)
        except Exception:
            # The effect may have happened; never echo adapter details.
            outcome = DispatchOutcome("reconcile_required", error=UNVERIFIED)
        if (
            type(outcome) is not DispatchOutcome
            or outcome.status not in (*_TERMINAL, "unavailable", "reconcile_required")
            or not _safe_text(outcome.invocation, 64)
            or not _safe_text(outcome.error, 200)
        ):
            outcome = DispatchOutcome("reconcile_required", error=UNVERIFIED)
        if outcome.status == "unavailable":
            # The adapter performed no effect, so the approval stays usable.
            self._ledger.release(key)
        else:
            self._ledger.record(key, outcome)
        return outcome
