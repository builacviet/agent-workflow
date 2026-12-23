"""Layer: Application
Responsibility: Verify and prepare an independent trusted source snapshot.
Dependencies: Typed worker contracts and injected narrow operations only.
"""

import time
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
        self.last_timings: dict[str, float] = {}
        self.last_cache_hit: bool | None = None

    def execute(self, request: PrepareRequest) -> PrepareResult:
        self.last_timings = {}
        self.last_cache_hit = None
        request.validate()
        context = request.context
        t_identity = time.monotonic()
        self._identity()
        self.last_timings["identity_ms"] = round(
            (time.monotonic() - t_identity) * 1000, 1
        )
        if self._ensure_branch is not None and request.input_sha == context.base_sha:
            t_branch = time.monotonic()
            self._ensure_branch(context.repository, context.branch, context.base_sha)
            self.last_timings["ensure_branch_ms"] = round(
                (time.monotonic() - t_branch) * 1000, 1
            )
        t_verify = time.monotonic()
        self._verify(
            context.repository, context.branch, context.base_sha, request.input_sha
        )
        self.last_timings["verify_ms"] = round((time.monotonic() - t_verify) * 1000, 1)
        try:
            self._prepare_source(context, request.input_sha)
        finally:
            source_owner = getattr(self._prepare_source, "__self__", None)
            ws_timings = getattr(source_owner, "last_timings", None)
            if isinstance(ws_timings, dict):
                self.last_timings.update(ws_timings)
            cache_hit = getattr(source_owner, "last_cache_hit", None)
            if isinstance(cache_hit, bool):
                self.last_cache_hit = cache_hit
        return PrepareResult()
