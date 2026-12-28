"""Layer: Application
Responsibility: Define contracts for a leadership-gated dispatch pass.
Dependencies: Domain dispatch identity and Python standard library.
"""

from dataclasses import dataclass
from typing import Protocol, TypedDict, TypeVar

from agent_workflow.domain.dispatch.identity import DispatchIdentity


@dataclass(frozen=True, slots=True)
class BlockedDispatchSummary:
    dispatch_id: str
    task_id: str
    status: str
    slot: int | None


@dataclass(frozen=True, slots=True)
class ExpiredActiveDispatch:
    dispatch_id: str
    task_id: str
    deadline: float


@dataclass(frozen=True, slots=True)
class DispatchClaim:
    dispatch_id: str
    task_id: str
    input_sha: str
    deadline: float
    round_number: int
    identity: DispatchIdentity
    resume_mode: str | None = None


class CoderAssignment(TypedDict):
    """Fields used at dispatch time. The Worker also receives the full assignment."""

    task_id: str
    completed_review_rounds: int
    status: str
    current_head_sha: str | None
    base_sha: str


_Assignment = TypeVar("_Assignment", bound=CoderAssignment, covariant=True)


class IDispatchLeadership(Protocol):
    def try_acquire(self) -> bool: ...

    def is_held(self) -> bool: ...

    def release(self) -> bool: ...


class IBaseShaResolver(Protocol):
    def resolve_base_sha(self, repository: str, branch: str = "main") -> str: ...


class IDispatchRepository(Protocol):
    def claim(
        self,
        task_ids: set[str] | None,
        timeout: int,
        *,
        track_pre_launch: bool = False,
    ) -> DispatchClaim | None: ...

    def finish(self, dispatch_id: str, sha: str) -> None: ...

    def block(
        self,
        dispatch_id: str,
        detail: str | None = None,
        *,
        pre_publish: bool = False,
    ) -> None: ...

    def escalate_local_test_failure(
        self, dispatch_id: str, task_id: str, detail: str
    ) -> None: ...

    def list_expired_active(
        self, *, now: float, grace_seconds: float
    ) -> tuple[ExpiredActiveDispatch, ...]: ...

    def recover_expired(
        self, dispatch_id: str, *, now: float, grace_seconds: float
    ) -> str | None: ...


class IWorkerPresence(Protocol):
    def is_running(self, dispatch_id: str) -> bool: ...


class ICoderAssignmentReader(Protocol[_Assignment]):
    def get_coder_assignment(self, task_id: str) -> _Assignment: ...
