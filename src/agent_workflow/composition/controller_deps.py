"""Layer: Composition
Responsibility: Resolve only the selected Controller dependency scope.
Dependencies: CI and Dispatch Composition providers and infrastructure logging.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

from agent_workflow.infrastructure.logging.json_formatter import (
    ci_log_scope as ci_log_scope,
)

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from agent_workflow.app_config import ResolvedControllerSettings
    from agent_workflow.application.ci.use_cases.reconcile_ci import ReconcileCiUseCase
    from agent_workflow.application.dispatch.run_dispatch_pass import (
        RunDispatchPassUseCase,
    )
    from agent_workflow.application.review.use_cases.run_review_pass import (
        RunReviewPassUseCase,
    )


def compose_ci(
    config: ResolvedControllerSettings,
) -> AbstractContextManager[ReconcileCiUseCase]:
    return import_module("agent_workflow.composition.ci_deps").compose_ci_execution(
        config
    )


def compose_dispatch(
    config: ResolvedControllerSettings,
) -> AbstractContextManager[RunDispatchPassUseCase]:
    deps = import_module("agent_workflow.composition.dispatch_deps")
    return deps.compose_dispatch_execution(config)


def compose_review(
    config: ResolvedControllerSettings,
) -> AbstractContextManager[RunReviewPassUseCase]:
    deps = import_module("agent_workflow.composition.review_deps")
    return deps.compose_review_execution(config)
