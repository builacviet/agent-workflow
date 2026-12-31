"""Layer: Composition
Responsibility: Preflight trusted adapters and scope dependencies for a dispatch pass.
Dependencies: Application Dispatch and runtime services, PostgreSQL and Worker adapters.
"""

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from typing import Protocol

from agent_workflow.app_config import (
    AppConfig,
    ResolvedControllerSettings,
    WorkerSettings,
)
from agent_workflow.application.ci.use_cases.track_ci_task import TrackCiTaskUseCase
from agent_workflow.application.dispatch.ports import (
    IBaseShaResolver,
    IWorkerPresence,
)
from agent_workflow.application.dispatch.recover_orphan_dispatches import (
    RecoverOrphanDispatchesUseCase,
)
from agent_workflow.application.dispatch.run_dispatch_pass import RunDispatchPassUseCase
from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
)
from agent_workflow.application.notifications import IOwnerNotifier
from agent_workflow.application.runtime.context_brief import IWorkerContextCompiler
from agent_workflow.application.runtime.corrective_comment import ICorrectivePrCommenter
from agent_workflow.application.runtime.dtos import RuntimeSpec
from agent_workflow.application.runtime.ports import (
    IAgentRuntimePlugin,
    RuntimeAdapters,
)
from agent_workflow.application.runtime.services.agent_execution import (
    AgentExecutionService,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
    GetCoderAssignmentUseCase,
)
from agent_workflow.composition.ci_deps import PostgresCiWriteScope
from agent_workflow.composition.dynamic_config_deps import (
    load_effective_agents_and_roles,
    load_runtime_models,
)
from agent_workflow.composition.review_deps import create_get_review_context_use_case
from agent_workflow.composition.task_handoff_deps import PostgresHandoffProvider
from agent_workflow.composition.worker_deps import create_runtime_adapters
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.runtime.dynamic_config import RuntimeModelConfig
from agent_workflow.infrastructure.database.repositories.dispatch_ledger import (
    PostgresDispatchLedger,
)
from agent_workflow.infrastructure.database.session_factory import (
    PostgresFactory,
    PostgresUnavailableError,
)
from agent_workflow.infrastructure.git.github_base_sha_resolver import (
    TrustedGitHubBaseShaResolver,
)
from agent_workflow.infrastructure.git.github_corrective_commenter import (
    TrustedGitHubCorrectiveCommenter,
)
from agent_workflow.infrastructure.notifications.telegram import (
    NoOpOwnerNotifier,
    load_optional_owner_notifier,
)
from agent_workflow.infrastructure.postgres_leadership import (
    LeadershipDomain,
    PostgresLeadershipLock,
)
from agent_workflow.infrastructure.runtime.agy_plugin import AgyCLIPlugin
from agent_workflow.infrastructure.runtime.codex_plugin import CodexCLIPlugin
from agent_workflow.infrastructure.runtime.context_compiler import (
    AstWorkerContextCompiler,
)
from agent_workflow.infrastructure.runtime.gemini_plugin import GeminiCLIPlugin
from agent_workflow.infrastructure.runtime.registry import (
    RuntimeRegistry,
    resolve_task_runtime_spec,
    runtime_spec_from_config,
)
from agent_workflow.infrastructure.runtime.worker_config import (
    validate_dispatch_worker_config,
)
from agent_workflow.infrastructure.runtime.worker_payload import (
    worker_assignment_payload,
)
from agent_workflow.infrastructure.runtime.worker_presence import (
    DockerWorkerPresence,
)
from agent_workflow.sandbox_state_paths import validate_sandbox_state_dir


class _RuntimePluginFactory(Protocol):
    def __call__(
        self,
        approved_image_id: str | None = None,
        *,
        allowed_models: Iterable[str] | None = None,
    ) -> IAgentRuntimePlugin: ...


_IMAGE_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
_RUNTIME_PLUGIN_FACTORIES: Mapping[str, _RuntimePluginFactory] = {
    "codex": CodexCLIPlugin,
    "gemini": GeminiCLIPlugin,
    "agy": AgyCLIPlugin,
}


def _resolve_runtime_image_id(
    config: WorkerSettings,
    app_config: AppConfig,
    runtime: str,
) -> str | None:
    for agent in app_config.agents:
        if (
            agent.enabled is True
            and agent.runtime == runtime
            and isinstance(agent.image, str)
            and _IMAGE_DIGEST_RE.fullmatch(agent.image)
        ):
            return agent.image
    if config.runtime == runtime:
        return config.agent_runtime_image_id
    return None


def _resolve_runtime_allowed_models(
    config: WorkerSettings,
    app_config: AppConfig,
    runtime: str,
    runtime_models: tuple[RuntimeModelConfig, ...] = (),
) -> tuple[str, ...] | None:
    if runtime_models:
        return tuple(
            item.model
            for item in runtime_models
            if item.runtime == runtime and item.enabled
        )
    models: list[str] = []
    seen: set[str] = set()

    def _add(value: object) -> None:
        if isinstance(value, str):
            stripped = value.strip()
            if stripped and stripped not in seen:
                seen.add(stripped)
                models.append(stripped)

    for agent in app_config.agents:
        if agent.enabled is not True or agent.runtime != runtime:
            continue
        allowed = getattr(agent, "allowed_models", None)
        if allowed is not None and not isinstance(allowed, (str, bytes)):
            for candidate in allowed:
                _add(candidate)
        _add(getattr(agent, "resolved_model", None))

    if models and config.runtime == runtime:
        _add(config.model)

    return tuple(models) if models else None


def _build_runtime_registry(
    config: WorkerSettings,
    app_config: AppConfig,
    runtime_models: tuple[RuntimeModelConfig, ...] = (),
    *,
    registry_provider: Callable[[], RuntimeRegistry] | None = None,
) -> RuntimeRegistry:
    plugins: list[IAgentRuntimePlugin] = []
    for runtime, plugin_factory in _RUNTIME_PLUGIN_FACTORIES.items():
        image_id = _resolve_runtime_image_id(config, app_config, runtime)
        if image_id is not None:
            models = _resolve_runtime_allowed_models(
                config, app_config, runtime, runtime_models
            )
            # An empty runtime catalog never falls back to the offline plugin defaults.
            if runtime_models and not models:
                continue
            plugin = plugin_factory(image_id, allowed_models=models)
            if runtime_models:
                allowed = {
                    (item.provider, item.model, effort)
                    for item in runtime_models
                    if item.enabled and item.runtime == runtime
                    for effort in (None, *item.supported_efforts)
                }
                combinations = plugin.manifest.supported_combinations & allowed
                if not combinations:
                    continue
                plugin.manifest = replace(
                    plugin.manifest, supported_combinations=combinations
                )
            plugins.append(plugin)
    if not plugins and not runtime_models:
        plugins.append(CodexCLIPlugin(config.agent_runtime_image_id))
    return RuntimeRegistry(tuple(plugins), registry_provider=registry_provider)


@contextmanager
def compose_dispatch_execution(
    settings: ResolvedControllerSettings,
    *,
    environ: Mapping[str, str] | None = None,
) -> Iterator[RunDispatchPassUseCase]:
    """Preflight the trusted adapters and lend one factory to the use case."""
    if type(settings) is not ResolvedControllerSettings or settings.worker is None:
        raise TypeError("Dispatch requires typed selected-mode settings")
    config, app_config = settings.worker, settings.app_config
    if type(app_config) is not AppConfig:
        raise TypeError("Dispatch requires explicit AppConfig")
    validate_sandbox_state_dir(app_config.sandbox_state_dir)
    catalog_factory: PostgresFactory | None = None

    def current_registry() -> RuntimeRegistry:
        # Preserve local-only preflight and share its registry with execution.
        if catalog_factory is None:
            return _build_runtime_registry(config, app_config)
        models = load_runtime_models(catalog_factory)
        if not models:
            raise RuntimeAdmissionError("runtime model catalog is empty")
        return _build_runtime_registry(config, app_config, models)

    try:
        registry = _build_runtime_registry(
            config, app_config, registry_provider=current_registry
        )
    except RuntimeAdmissionError:
        raise InvalidApplicationRequestError(
            "invalid PostgreSQL dispatch Worker configuration"
        ) from None
    validate_dispatch_worker_config(config, registry)
    owner_notifier = load_optional_owner_notifier(environ)
    with PostgresFactory.open(app_config) as factory:
        catalog_factory = factory
        if isinstance(owner_notifier, NoOpOwnerNotifier):
            use_case = create_dispatch_use_case(
                config, factory, registry=registry, app_config=app_config
            )
        else:
            use_case = create_dispatch_use_case(
                config,
                factory,
                registry=registry,
                app_config=app_config,
                owner_notifier=owner_notifier,
            )
        orphan_recovery = create_orphan_recovery_use_case(
            config,
            factory,
            owner_notifier=owner_notifier,
        )
        setattr(use_case, "recover_orphan_dispatches", orphan_recovery.execute)
        yield use_case


def create_dispatch_use_case(
    config: WorkerSettings,
    factory: PostgresFactory,
    *,
    registry: RuntimeRegistry,
    app_config: AppConfig,
    owner_notifier: IOwnerNotifier | None = None,
    context_compiler: IWorkerContextCompiler | None = None,
    corrective_commenter: ICorrectivePrCommenter | None = None,
) -> RunDispatchPassUseCase:
    if type(registry) is not RuntimeRegistry:
        raise TypeError("Dispatch requires the composed runtime registry")
    identity = DispatchIdentity(
        config.app_id,
        config.installation_id,
        config.app_slug,
        config.bot_id,
    )
    if not isinstance(factory, PostgresFactory):
        raise TypeError("an opened PostgresFactory is required")
    if getattr(factory, "_closed", True):
        raise PostgresUnavailableError("PostgreSQL factory is closed")
    ci_scope = PostgresCiWriteScope(factory)
    handoff_provider = PostgresHandoffProvider(factory)
    dispatch = PostgresDispatchLedger(
        factory, role="dev", phase="code", identity=identity
    )
    ci_tracking = TrackCiTaskUseCase(ci_scope)
    leadership = PostgresLeadershipLock(factory, LeadershipDomain.CONTROLLER)
    if (
        type(handoff_provider) is not PostgresHandoffProvider
        or handoff_provider.factory is not factory
    ):
        raise TypeError("Dispatch requires the composed PostgreSQL handoff provider")
    if (
        type(ci_scope) is not PostgresCiWriteScope
        or ci_scope.factory is not factory
        or not isinstance(ci_tracking, TrackCiTaskUseCase)
        or ci_tracking._scope is not ci_scope
    ):
        raise TypeError("Dispatch requires the composed PostgreSQL CI scope")
    assignment = GetCoderAssignmentUseCase(
        context=create_get_review_context_use_case(factory)
    )

    for role in app_config.roles:
        if role.id == "dev" and role.phase == "code":
            dev_instruction_paths = (role.role_instructions, role.phase_instructions)
            break
    else:
        dev_instruction_paths = None

    resolved_commenter: ICorrectivePrCommenter | None = corrective_commenter
    resolved_base_sha_resolver: IBaseShaResolver | None = None
    has_github_app = (
        bool(config.pem)
        and config.app_id > 0
        and config.installation_id > 0
        and bool(config.app_slug.strip())
        and config.bot_id > 0
    )
    if resolved_commenter is None and has_github_app:
        resolved_commenter = TrustedGitHubCorrectiveCommenter(config)
    if has_github_app:
        resolved_base_sha_resolver = TrustedGitHubBaseShaResolver(config)

    agent_execution = AgentExecutionService(
        adapter_factory=partial(
            _create_runtime_adapters,
            config,
            factory,
            handoff_provider,
            handoff_provider,
            ci_scope,
            ci_tracking,
            dispatch,
            leadership,
            app_config=app_config,
        ),
        runtime_spec=partial(runtime_spec_from_config, config),
        task_runtime_spec=partial(
            _resolve_dynamic_task_spec, config, factory, app_config
        ),
        registry=registry,
        assignment_payload=worker_assignment_payload,
        dispatch=dispatch,
        handoff_provider=handoff_provider,
        ci=ci_tracking,
        require_ci_tracking=True,
        context_compiler=(
            context_compiler
            if context_compiler is not None
            else AstWorkerContextCompiler()
        ),
        dev_instruction_paths=dev_instruction_paths,
        corrective_commenter=resolved_commenter,
    )

    return RunDispatchPassUseCase(
        leadership=leadership,
        dispatch=dispatch,
        assignment=assignment,
        agent_execution=agent_execution,
        owner_notifier=owner_notifier,
        base_sha_resolver=resolved_base_sha_resolver,
    )


def create_orphan_recovery_use_case(
    config: WorkerSettings,
    factory: PostgresFactory,
    *,
    owner_notifier: IOwnerNotifier | None = None,
    worker_presence: IWorkerPresence | None = None,
    grace_seconds: float = 60.0,
) -> RecoverOrphanDispatchesUseCase:
    """Assemble orphan ACTIVE dispatch recovery sharing the Controller factory."""
    identity = DispatchIdentity(
        config.app_id,
        config.installation_id,
        config.app_slug,
        config.bot_id,
    )
    dispatch = PostgresDispatchLedger(
        factory, role="dev", phase="code", identity=identity
    )
    leadership = PostgresLeadershipLock(factory, LeadershipDomain.CONTROLLER)
    notifier = owner_notifier if owner_notifier is not None else NoOpOwnerNotifier()
    presence = (
        worker_presence if worker_presence is not None else DockerWorkerPresence()
    )
    return RecoverOrphanDispatchesUseCase(
        leadership=leadership,
        dispatch=dispatch,
        worker_presence=presence,
        owner_notifier=notifier,
        grace_seconds=grace_seconds,
    )


def _create_runtime_adapters(
    config: WorkerSettings,
    factory: PostgresFactory,
    handoff_provider: PostgresHandoffProvider,
    expected_handoff_provider: PostgresHandoffProvider,
    ci_scope: PostgresCiWriteScope,
    ci_tracking: TrackCiTaskUseCase,
    dispatch: PostgresDispatchLedger,
    leadership: PostgresLeadershipLock,
    leadership_guard: Callable[[], None],
    *,
    app_config: AppConfig,
) -> RuntimeAdapters:
    if (
        type(handoff_provider) is not PostgresHandoffProvider
        or handoff_provider is not expected_handoff_provider
    ):
        raise TypeError("Worker requires the composed PostgreSQL handoff provider")
    if (
        type(ci_scope) is not PostgresCiWriteScope
        or not isinstance(ci_tracking, TrackCiTaskUseCase)
        or ci_tracking._scope is not ci_scope
        or not isinstance(factory, PostgresFactory)
    ):
        raise TypeError(
            "Worker requires PostgreSQL dispatch, CI state and Controller guard"
        )
    if (
        handoff_provider.factory is not factory
        or ci_scope.factory is not factory
        or (
            isinstance(dispatch, PostgresDispatchLedger)
            and dispatch.factory is not factory
        )
    ):
        raise TypeError("Worker dependencies must share the open Controller factory")
    return create_runtime_adapters(
        config,
        dispatch,
        leadership,
        leadership_guard,
        app_config=app_config,
        allowed_agents_provider=lambda: load_effective_agents_and_roles(
            factory, app_config
        )[0],
    )


def _resolve_dynamic_task_spec(
    config: WorkerSettings,
    factory: PostgresFactory,
    app_config: AppConfig,
    assignment: CoderAssignmentOutput,
) -> RuntimeSpec:
    effective_agents, effective_roles = load_effective_agents_and_roles(
        factory, app_config
    )
    return resolve_task_runtime_spec(
        config,
        effective_agents,
        assignment,
        roles=effective_roles,
    )
