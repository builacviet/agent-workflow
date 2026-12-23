"""Layer: Composition
Responsibility: Compose a trusted Worker from Controller dependencies.
Dependencies: Application operations and PostgreSQL adapters.
"""

from collections.abc import Callable

from agent_workflow.app_config import AppConfig, WorkerSettings
from agent_workflow.application.runtime.ports import RuntimeAdapters
from agent_workflow.infrastructure.config.controller_settings import AgentSettings
from agent_workflow.infrastructure.database.repositories.dispatch_ledger import (
    PostgresDispatchLedger,
)
from agent_workflow.infrastructure.database.session_factory import PostgresFactory
from agent_workflow.infrastructure.postgres_leadership import (
    LeadershipDomain,
    PostgresLeadershipLock,
)
from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime
from agent_workflow.infrastructure.runtime.sandbox import SandboxManager
from agent_workflow.infrastructure.runtime.workspace import RuntimeWorkspace
from agent_workflow.sandbox_state_paths import validate_sandbox_state_dir


def create_runtime_adapters(
    config: WorkerSettings,
    dispatch: PostgresDispatchLedger,
    leadership: PostgresLeadershipLock,
    leadership_guard: Callable[[], None],
    *,
    app_config: AppConfig,
    allowed_agents: tuple[AgentSettings, ...] | None = None,
    allowed_agents_provider: Callable[[], tuple[AgentSettings, ...]] | None = None,
) -> RuntimeAdapters:
    """Borrow the Controller's adapters and its raising guard for this claim.

    Constructing the runtime performs no ownership check or Worker execution.
    The Controller caller owns the factory and the leadership session.
    """
    if (
        not isinstance(dispatch, PostgresDispatchLedger)
        or (dispatch.role, dispatch.phase) != ("dev", "code")
        or not isinstance(leadership, PostgresLeadershipLock)
        or leadership._key["domain"] != LeadershipDomain.CONTROLLER
        or not callable(leadership_guard)
    ):
        raise TypeError(
            "Worker requires PostgreSQL dispatch, CI state and Controller guard"
        )

    factory = dispatch.factory
    if (
        not isinstance(factory, PostgresFactory)
        or factory._closed
        or leadership._factory is not factory
    ):
        raise TypeError("Worker dependencies must share the open Controller factory")
    if leadership._retired:
        raise PermissionError("Worker requires active Controller leadership")

    def guard() -> bool:
        # The dispatch guard raises on loss. Also verify the borrowed lock itself
        # so a callback for another ownership lifetime cannot authorize work.
        return (
            not factory._closed
            and leadership_guard() is None
            and leadership.is_held() is True
        )

    if type(app_config) is not AppConfig:
        raise TypeError("Worker requires explicit AppConfig")
    sandbox = SandboxManager(
        fence_dir=validate_sandbox_state_dir(app_config.sandbox_state_dir)
    )
    return RuntimeAdapters(
        engine=DockerRuntime(
            config,
            sandbox=sandbox,
            dispatch=dispatch,
            leadership_guard=guard,
            allowed_agents=(
                allowed_agents if allowed_agents is not None else app_config.agents
            ),
            allowed_agents_provider=allowed_agents_provider,
            credentials=app_config.credentials,
        ),
        workspace=RuntimeWorkspace(config),
    )
