"""Layer: Infrastructure
Responsibility: Commander dispatch adapter boundary and in-process write coordination.
Dependencies: Standard library and Tech Lead application contracts.
"""

from __future__ import annotations

from threading import Lock

from agent_workflow.application.techlead.dtos import ApprovalSnapshot, DispatchOutcome
from agent_workflow.application.techlead.exceptions import TechLeadError

NOT_ACTIVATED = "Commander dispatch transport is not activated"
_MAX_LEDGER_ENTRIES = 1024


class UnactivatedCommanderDispatch:
    """Default adapter: no trusted MCP-to-Commander transport exists yet.

    LEAN-02 runs as a same-UID operator CLI on the Commander host. This service
    must not shell out, mount a Docker socket or forward credentials to reach
    it, so dispatch reports ``unavailable`` without any effect until a trusted
    transport is separately approved and activated.
    """

    async def start(self, snapshot: ApprovalSnapshot) -> DispatchOutcome:
        return DispatchOutcome("unavailable", error=NOT_ACTIVATED)


class InProcessDispatchLedger:
    """Records every attempt that may have had effects; never forgets one.

    Durable duplicate prevention remains Commander's fresh branch/worktree and
    registry gates; this ledger stops this process from re-sending an approval.
    """

    def __init__(self, *, max_entries: int = _MAX_LEDGER_ENTRIES) -> None:
        self._attempts: dict[str, DispatchOutcome] = {}
        self._max_entries = max_entries
        self._lock = Lock()

    def claim(self, key: str) -> DispatchOutcome | None:
        with self._lock:
            prior = self._attempts.get(key)
            if prior is not None:
                return prior
            if len(self._attempts) >= self._max_entries:
                raise TechLeadError("Dispatch ledger capacity reached; reconcile first")
            self._attempts[key] = DispatchOutcome("reconcile_required")
            return None

    def record(self, key: str, outcome: DispatchOutcome) -> None:
        with self._lock:
            self._attempts[key] = outcome

    def release(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)


class InProcessTaskGuard:
    """Fail fast instead of waiting, so concurrent writes never interleave."""

    def __init__(self) -> None:
        self._active: set[str] = set()
        self._lock = Lock()

    def acquire(self, task_id: str) -> bool:
        with self._lock:
            if task_id in self._active:
                return False
            self._active.add(task_id)
            return True

    def release(self, task_id: str) -> None:
        with self._lock:
            self._active.discard(task_id)
