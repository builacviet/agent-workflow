"""Layer: Application
Responsibility: Recover expired dispatches after confirming worker absence.
Dependencies: Dispatch ports, Owner notification port, and Domain repository identity.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable

from agent_workflow.application.dispatch.ports import (
    IDispatchLeadership,
    IDispatchRepository,
    IWorkerPresence,
)
from agent_workflow.application.notifications import (
    IOwnerNotifier,
    OwnerNotification,
)
from agent_workflow.domain.task.authorization import REPOSITORY


class RecoverOrphanDispatchesUseCase:
    def __init__(
        self,
        leadership: IDispatchLeadership,
        dispatch: IDispatchRepository,
        worker_presence: IWorkerPresence,
        owner_notifier: IOwnerNotifier,
        *,
        grace_seconds: float = 60.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if (
            isinstance(grace_seconds, bool)
            or not isinstance(grace_seconds, (int, float))
            or not math.isfinite(grace_seconds)
            or not 0 <= grace_seconds <= 3600
        ):
            raise ValueError("grace_seconds must be between 0 and 3600")
        if not callable(clock):
            raise ValueError("clock must be callable")
        self._leadership = leadership
        self._dispatch = dispatch
        self._worker_presence = worker_presence
        self._owner_notifier = owner_notifier
        self._grace_seconds = float(grace_seconds)
        self._clock = clock

    def execute(self) -> int:
        """Recover expired orphan claims; return the number transitioned."""
        if not self._leadership.try_acquire():
            return 0
        recovered = 0

        def guard() -> None:
            if self._leadership.is_held() is not True:
                raise PermissionError("Dispatch leadership lost during recovery")

        try:
            now = self._clock()
            guard()
            candidates = self._dispatch.list_expired_active(
                now=now, grace_seconds=self._grace_seconds
            )
            guard()
            for candidate in candidates:
                guard()
                running = self._worker_presence.is_running(candidate.dispatch_id)
                guard()
                if running:
                    continue
                status = self._dispatch.recover_expired(
                    candidate.dispatch_id,
                    now=self._clock(),
                    grace_seconds=self._grace_seconds,
                )
                guard()
                if status is None:
                    continue
                recovered += 1
                self._owner_notifier.notify(
                    OwnerNotification(
                        event_type="BLOCKED",
                        task_id=candidate.task_id,
                        repository=REPOSITORY,
                        dispatch_id=candidate.dispatch_id,
                        summary=f"Expired orphan dispatch recovered as {status}.",
                    )
                )
                guard()
            return recovered
        finally:
            self._leadership.release()
