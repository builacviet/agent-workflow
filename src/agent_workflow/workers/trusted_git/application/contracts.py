"""Layer: Application
Responsibility: Immutable worker requests/results and narrow operation contracts.
Dependencies: Standard library and canonical workflow identity/errors only.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from agent_workflow.contracts.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.contracts.workflow_identity import REPOSITORY, validate_sha


class GitHubHttpStatusError(RuntimeExecutionError):
    """Sanitized numeric HTTP status failure from GitHub App transport."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"GitHub App request failed with HTTP {status_code}")


class Missing(Enum):
    VALUE = "missing"


def require_text(value: object) -> None:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeContractError("nonempty worker string required")


def require_paths(value: object) -> None:
    if not isinstance(value, tuple):
        raise RuntimeContractError("immutable worker paths required")
    for item in value:
        require_text(item)


@dataclass(frozen=True)
class PrepareContext:
    repository: str
    branch: str
    base_sha: str

    def validate(self) -> None:
        require_text(self.repository)
        require_text(self.branch)
        if self.repository != REPOSITORY or self.branch in {"main", "master"}:
            raise RuntimeAdmissionError("unauthorized repository or branch")
        validate_sha(self.base_sha)


@dataclass(frozen=True)
class PublishContext(PrepareContext):
    task_id: str
    context_paths: tuple[str, ...]
    current_head_sha: str | None | Missing = Missing.VALUE
    status: str | Missing = Missing.VALUE
    completed_review_rounds: int | Missing = Missing.VALUE
    title: str | Missing = Missing.VALUE

    def validate(self) -> None:
        super().validate()
        require_text(self.task_id)
        require_paths(self.context_paths)
        if (
            self.current_head_sha is not Missing.VALUE
            and self.current_head_sha is not None
        ):
            validate_sha(self.current_head_sha)
        if self.status is not Missing.VALUE:
            require_text(self.status)
        if self.completed_review_rounds is not Missing.VALUE and (
            type(self.completed_review_rounds) is not int
            or self.completed_review_rounds < 0
        ):
            raise RuntimeContractError("missing corrective PR: invalid review rounds")
        if self.title is not Missing.VALUE:
            require_text(self.title)


@dataclass(frozen=True)
class PrepareRequest:
    context: PrepareContext
    input_sha: str

    def validate(self) -> None:
        if not isinstance(self.context, PrepareContext):
            raise RuntimeContractError("typed prepare context required")
        self.context.validate()
        validate_sha(self.input_sha)


@dataclass(frozen=True)
class PublishRequest:
    context: PublishContext
    input_sha: str
    write_paths: tuple[str, ...]
    handoff_path: str
    test_summary: str

    def validate(self) -> None:
        if not isinstance(self.context, PublishContext):
            raise RuntimeContractError("typed publish context required")
        self.context.validate()
        validate_sha(self.input_sha)
        require_paths(self.write_paths)
        require_text(self.handoff_path)
        require_text(self.test_summary)


@dataclass(frozen=True)
class PrepareResult:
    """Internal completion only; Prepare has no wire receipt."""


@dataclass(frozen=True)
class PublishResult:
    task_id: str
    repository: str
    branch: str
    base_sha: str
    head_sha: str
    input_sha: str
    pr_url: str


@dataclass(frozen=True)
class Change:
    path: str
    content: bytes | None
    mode: str


@dataclass(frozen=True)
class PublicationSelection:
    number: int


@dataclass(frozen=True)
class PublicationReceipt:
    number: int
    url: str


class PrepareSource(Protocol):
    def __call__(self, context: PrepareContext, input_sha: str) -> None: ...


class PublicationWorkspace(Protocol):
    def collect(self, input_sha: str, paths: tuple[str, ...]) -> tuple[Change, ...]: ...
    def stage(self, entries: tuple[Change, ...]) -> None: ...
    def commit(self, task_id: str) -> str: ...
    def push(self, branch: str) -> None: ...


class WritableOperation(Protocol):
    def __call__(self, path: str, paths: tuple[str, ...]) -> bool: ...


class VerifyOperation(Protocol):
    def __call__(
        self, repository: str, branch: str, base_sha: str, input_sha: str
    ) -> None: ...


class EnsureBranchOperation(Protocol):
    def __call__(self, repository: str, branch: str, base_sha: str) -> None: ...


class PublicationClient(Protocol):
    def select(self, branch: str) -> PublicationSelection | None: ...
    def publish(
        self, selection: PublicationSelection | None, branch: str, title: str, body: str
    ) -> PublicationReceipt: ...
