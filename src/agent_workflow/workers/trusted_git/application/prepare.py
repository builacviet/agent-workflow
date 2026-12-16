"""Layer: Application
Responsibility: Verify and prepare an independent trusted source snapshot.
Dependencies: Typed worker contracts and injected narrow operations only.
"""

from collections.abc import Callable

from agent_workflow.workers.trusted_git.application.contracts import (
    EnsureBranchOperation,
    PrepareRequest,
    PrepareResult,
    PrepareSource,
    VerifyOperation,
)


class PrepareUseCase:
    def __init__(
        self,
        *,
        identity: Callable[[], tuple[str, str]],
        verify: VerifyOperation,
        prepare_source: PrepareSource,
        ensure_branch: EnsureBranchOperation | None = None,
    ) -> None:
        self._identity, self._verify = identity, verify
        self._prepare_source = prepare_source
        self._ensure_branch = ensure_branch

    def execute(self, request: PrepareRequest) -> PrepareResult:
        request.validate()
        context = request.context
        self._identity()
        if self._ensure_branch is not None and request.input_sha == context.base_sha:
            self._ensure_branch(context.repository, context.branch, context.base_sha)
        self._verify(
            context.repository, context.branch, context.base_sha, request.input_sha
        )
        self._prepare_source(context, request.input_sha)
        return PrepareResult()
