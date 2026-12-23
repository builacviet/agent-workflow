"""Layer: Composition
Responsibility: Assemble review context reads and autonomous review-pass execution scopes.
Dependencies: Review use cases, PostgreSQL readers/repositories, runtime registry, and reviewer adapters.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from time import time
from uuid import uuid4

from agent_workflow.app_config import AppConfig, ResolvedControllerSettings
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.review.dtos import ReviewQueueItem
from agent_workflow.application.review.use_cases.claim_review import ClaimReviewUseCase
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
    GetReviewContextUseCase,
)
from agent_workflow.application.review.use_cases.list_review_queue import (
    ListReviewQueueUseCase,
)
from agent_workflow.application.review.use_cases.run_review_pass import (
    RunReviewPassUseCase,
)
from agent_workflow.application.review.use_cases.submit_review import (
    SubmitReviewUseCase,
)
from agent_workflow.application.review.use_cases.write_contracts import (
    ClaimReviewInput,
    ClaimReviewOutput,
    SubmitReviewInput,
    SubmitReviewOutput,
)
from agent_workflow.application.runtime.dtos import RuntimeSpec
from agent_workflow.composition.dynamic_config_deps import (
    load_effective_agents_and_roles,
)
from agent_workflow.infrastructure.database.readers.ci_digest_reader import (
    SqlAlchemyCiDigestReader,
)
from agent_workflow.infrastructure.database.readers.review_context_reader import (
    ReviewRepositories,
    SqlAlchemyReviewContextReader,
)
from agent_workflow.infrastructure.database.readers.review_queue_reader import (
    PostgresReviewQueueReader,
)
from agent_workflow.infrastructure.database.repositories.review_lease_repository import (
    PostgresReviewLeaseRepository,
)
from agent_workflow.infrastructure.database.repositories.review_repository import (
    SqlAlchemyReviewRepository,
)
from agent_workflow.infrastructure.database.repositories.review_writes import (
    PostgresReviewWrites,
)
from agent_workflow.infrastructure.database.repositories.task_repository import (
    SqlAlchemyTaskRepository,
)
from agent_workflow.infrastructure.database.session_factory import PostgresFactory
from agent_workflow.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from agent_workflow.infrastructure.notifications.telegram import (
    load_optional_owner_notifier,
)
from agent_workflow.infrastructure.review.bundle_builder import LocalReviewBundleBuilder
from agent_workflow.infrastructure.review.docker_reviewer import (
    EphemeralDockerReviewExecutor,
)
from agent_workflow.infrastructure.review.github_publisher import (
    TrustedGitHubReviewPublisher,
)
from agent_workflow.infrastructure.runtime.registry import resolve_phase_runtime_spec

_TECHLEAD_GITHUB_ENV_KEYS = (
    "TECHLEAD_GITHUB_APP_ID",
    "TECHLEAD_GITHUB_INSTALLATION_ID",
    "TECHLEAD_GITHUB_APP_SLUG",
    "TECHLEAD_GITHUB_BOT_ID",
    "TECHLEAD_GITHUB_KEY_FILE",
)


def _load_optional_github_publisher(
    environ: Mapping[str, str] | None = None,
    *,
    app_config: AppConfig | None = None,
) -> TrustedGitHubReviewPublisher | None:
    """Opt-in host-side GitHub review publisher from identities.reviewer or env vars."""
    source = os.environ if environ is None else environ
    if app_config is not None and any(
        item.id == "reviewer" for item in app_config.identities
    ):
        techlead_cfg = app_config.resolve_techlead_github(source)
        if techlead_cfg is None:
            return None
        return TrustedGitHubReviewPublisher(techlead_cfg)
    if not any(source.get(key) for key in _TECHLEAD_GITHUB_ENV_KEYS):
        return None
    return TrustedGitHubReviewPublisher(AppConfig.techlead_github(source))


def create_get_review_context_use_case(
    factory: PostgresFactory,
) -> GetReviewContextUseCase:
    """Borrow the caller's factory for per-execution read scopes."""

    @contextmanager
    def open_repositories() -> Iterator[ReviewRepositories]:
        with (
            factory.get_scoped_session() as session,
            SqlAlchemyUnitOfWork(session, read_only=True),
        ):
            yield SqlAlchemyTaskRepository(session), SqlAlchemyReviewRepository(session)

    return GetReviewContextUseCase(
        reader=SqlAlchemyReviewContextReader(open_repositories)
    )


class _ScopedListReviewQueue:
    """Open a short-lived PostgreSQL session only for the queue read."""

    def __init__(self, factory: PostgresFactory, *, require_ci: bool) -> None:
        self._factory = factory
        self._require_ci = require_ci

    def execute(
        self, requested_effort: str | None = None
    ) -> tuple[ReviewQueueItem, ...]:
        with self._factory.get_scoped_session() as session:
            return ListReviewQueueUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresReviewLeaseRepository(session),
                PostgresReviewQueueReader(session),
                require_ci=self._require_ci,
                clock=time,
            ).execute(requested_effort)


class _ScopedClaimReview:
    """Open a short-lived PostgreSQL session only for the atomic claim transaction."""

    def __init__(self, factory: PostgresFactory, *, require_ci: bool) -> None:
        self._factory = factory
        self._require_ci = require_ci

    def execute(self, request: ClaimReviewInput) -> ClaimReviewOutput:
        with self._factory.get_scoped_session() as session:
            return ClaimReviewUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresReviewWrites(session),
                clock=time,
                token=lambda: uuid4().hex,
                require_ci=self._require_ci,
            ).execute(request)


class _ScopedSubmitReview:
    """Open a short-lived PostgreSQL session only for the atomic submit transaction."""

    def __init__(self, factory: PostgresFactory, *, require_ci: bool) -> None:
        self._factory = factory
        self._require_ci = require_ci

    def execute(self, request: SubmitReviewInput) -> SubmitReviewOutput:
        with self._factory.get_scoped_session() as session:
            return SubmitReviewUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresReviewWrites(session),
                clock=time,
                token=lambda: uuid4().hex,
                require_ci=self._require_ci,
            ).execute(request)


class _ScopedExpireReviewAttempt:
    """Open a short-lived PostgreSQL session only to expire an active review attempt."""

    def __init__(self, factory: PostgresFactory) -> None:
        self._factory = factory

    def expire_attempt(self, claim_token: str) -> None:
        with self._factory.get_scoped_session() as session:
            with SqlAlchemyUnitOfWork(session) as uow:
                changed = PostgresReviewLeaseRepository(session).expire_attempt(
                    claim_token, now=time()
                )
                if changed:
                    uow.commit()


@contextmanager
def compose_review_execution(
    settings: ResolvedControllerSettings,
    *,
    repo_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Iterator[RunReviewPassUseCase]:
    """Assemble scoped PostgreSQL and ephemeral reviewer dependencies for --review-once."""
    if type(settings) is not ResolvedControllerSettings:
        raise TypeError("Review pass requires typed selected-mode settings")
    app_config = settings.app_config
    if type(app_config) is not AppConfig or app_config.system is None:
        raise InvalidApplicationRequestError(
            "Review pass requires canonical YAML AppConfig with system.scratch"
        )

    scratch_root = Path(app_config.system.scratch)
    checkout_path = repo_path if repo_path is not None else Path.cwd()
    allowed_write_paths_by_task = (
        {task.id: task.write_paths for task in app_config.dispatch.tasks}
        if app_config.dispatch is not None
        else None
    )

    def resolve_reviewer_spec(context: GetReviewContextOutput) -> RuntimeSpec:
        effective_agents, effective_roles = load_effective_agents_and_roles(
            factory, app_config
        )
        return resolve_phase_runtime_spec(
            spec_json=context.task.spec_json,
            agents=effective_agents,
            roles=effective_roles,
            phase_key="reviewer.review",
        )

    owner_notifier = load_optional_owner_notifier(environ)

    with PostgresFactory.open(app_config) as factory:
        list_queue = _ScopedListReviewQueue(
            factory, require_ci=app_config.ci_gate_required
        )
        get_context = create_get_review_context_use_case(factory)
        claim_review = _ScopedClaimReview(
            factory, require_ci=app_config.ci_gate_required
        )
        submit_review = _ScopedSubmitReview(
            factory, require_ci=app_config.ci_gate_required
        )
        attempt_expirer = _ScopedExpireReviewAttempt(factory)
        ci_digest_reader = SqlAlchemyCiDigestReader(factory.get_scoped_session)
        bundle_builder = LocalReviewBundleBuilder(
            scratch_root=scratch_root,
            repo_path=checkout_path,
            ci_digest_reader=ci_digest_reader,
            allowed_write_paths_by_task=allowed_write_paths_by_task,
        )
        executor = EphemeralDockerReviewExecutor(
            agents=app_config.agents,
            credentials=app_config.credentials,
        )
        reviewer_instruction_paths = next(
            (
                (role.role_instructions, role.phase_instructions)
                for role in app_config.roles
                if role.id == "reviewer" and role.phase == "review"
            ),
            None,
        )
        github_publisher = _load_optional_github_publisher(
            environ, app_config=app_config
        )
        yield RunReviewPassUseCase(
            list_queue=list_queue,  # type: ignore[arg-type]
            get_context=get_context,
            claim_review=claim_review,  # type: ignore[arg-type]
            submit_review=submit_review,  # type: ignore[arg-type]
            bundle_builder=bundle_builder,
            attempt_expirer=attempt_expirer,
            executor=executor,
            resolve_runtime_spec=resolve_reviewer_spec,
            github_publisher=github_publisher,
            pr_number_reader=ci_digest_reader,
            owner_notifier=owner_notifier,
            reviewer_instruction_paths=reviewer_instruction_paths,
            repo_path=checkout_path,
        )
