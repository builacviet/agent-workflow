"""Layer: Composition
Responsibility: Preflight Controller credentials and scope CI dependencies.
Dependencies: Application CI, PostgreSQL adapters and Controller GitHub adapters.
"""

import os
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass

from sqlalchemy.orm import Session

from agent_workflow.app_config import GitHubSettings, ResolvedControllerSettings
from agent_workflow.application.ci.ports import (
    ICiBusinessWriteRepository,
    ICiChecksReader,
    ICiRepairRepository,
)
from agent_workflow.application.ci.use_cases.acknowledge_ci_event import (
    AcknowledgeCiEventUseCase,
)
from agent_workflow.application.ci.use_cases.reconcile_ci import ReconcileCiUseCase
from agent_workflow.application.ci.use_cases.record_ci_evidence import (
    RecordCiEvidenceUseCase,
)
from agent_workflow.application.ci.use_cases.request_ci_repair import (
    RequestCiRepairUseCase,
)
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.notifications import IOwnerNotifier
from agent_workflow.application.shared.unit_of_work import IUnitOfWork
from agent_workflow.infrastructure.ci.github_checks import ControllerChecksClient
from agent_workflow.infrastructure.ci.guarded_adapters import (
    GuardedCiChecks,
    GuardedCiReader,
)
from agent_workflow.infrastructure.ci.leadership_scope import PostgresCiLeadershipScope
from agent_workflow.infrastructure.ci.repair_repository import (
    SqlAlchemyCiRepairRepository,
)
from agent_workflow.infrastructure.database.repositories.ci_state_reader import (
    SessionScope,
    SqlAlchemyCiStateReader,
)
from agent_workflow.infrastructure.database.repositories.ci_state_repository import (
    SqlAlchemyCiAcknowledgmentRepository,
    SqlAlchemyCiStateRepository,
)
from agent_workflow.infrastructure.database.session_factory import PostgresFactory
from agent_workflow.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from agent_workflow.infrastructure.github.app_token import ControllerAppToken
from agent_workflow.infrastructure.github.client import GitHubClient


@dataclass(frozen=True)
class PostgresCiWriteScope:
    """Construct a fresh shared-Session UoW and repository per invocation."""

    factory: PostgresFactory

    @contextmanager
    def __call__(self) -> Iterator[tuple[IUnitOfWork, ICiBusinessWriteRepository]]:
        with self.factory.get_scoped_session() as session:
            yield (
                SqlAlchemyUnitOfWork(session=session, profile="ci_write"),
                SqlAlchemyCiStateRepository(session=session),
            )


@dataclass(frozen=True)
class PostgresCiRepairScope:
    """Construct a fresh shared-Session UoW and CI repair repository per invocation."""

    factory: PostgresFactory

    @contextmanager
    def __call__(self) -> Iterator[tuple[IUnitOfWork, ICiRepairRepository]]:
        with self.factory.get_scoped_session() as session:
            yield (
                SqlAlchemyUnitOfWork(session=session, profile="ci_write"),
                SqlAlchemyCiRepairRepository(session=session),
            )


def create_ci_state_adapters(
    factory: PostgresFactory,
) -> tuple[SqlAlchemyCiStateReader, SqlAlchemyCiAcknowledgmentRepository]:
    """Wire adapters without a technology-specific dependency bundle.

    Resolve sessions at invocation time for correct late binding, without
    acquiring a database session during dependency assembly.
    """

    def session_scope() -> AbstractContextManager[Session]:
        return factory.get_scoped_session()

    provider: SessionScope = session_scope
    return (
        SqlAlchemyCiStateReader(session_scope=provider),
        SqlAlchemyCiAcknowledgmentRepository(session_scope=provider),
    )


def create_ci_reconcile_use_case(
    factory: PostgresFactory,
    checks: ICiChecksReader,
    *,
    installation_id: int,
    notifier: IOwnerNotifier | None = None,
    pr_reconciliation_interval_seconds: float | None = None,
) -> ReconcileCiUseCase:
    """Assemble guarded CI Application graph once per command scope."""
    reader, repository = create_ci_state_adapters(factory)
    leadership = PostgresCiLeadershipScope(factory=factory)
    interval_kwargs: dict[str, float] = {}
    if pr_reconciliation_interval_seconds is not None:
        interval_kwargs["pr_reconciliation_interval_seconds"] = (
            pr_reconciliation_interval_seconds
        )
    return ReconcileCiUseCase(
        reader=GuardedCiReader(reader=reader, require_owner=leadership.require_owner),
        checks=GuardedCiChecks(checks=checks, require_owner=leadership.require_owner),
        recorder=RecordCiEvidenceUseCase(scope=PostgresCiWriteScope(factory=factory)),
        acknowledger=AcknowledgeCiEventUseCase(repository=repository),
        leadership=leadership,
        installation_id=installation_id,
        repair_requester=RequestCiRepairUseCase(
            scope=PostgresCiRepairScope(factory=factory)
        ),
        notifier=notifier,
        **interval_kwargs,
    )


def _resolve_pr_reconciliation_interval(
    environ: Mapping[str, str] | None = None,
) -> float | None:
    env = os.environ if environ is None else environ
    raw = env.get("WFC_PR_RECONCILIATION_INTERVAL_SECONDS")
    if raw is None or not raw.strip():
        return None
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise InvalidApplicationRequestError(
            "WFC_PR_RECONCILIATION_INTERVAL_SECONDS must be a number between 180 and 300"
        ) from exc
    if not 180 <= value <= 300:
        raise InvalidApplicationRequestError(
            "WFC_PR_RECONCILIATION_INTERVAL_SECONDS must be between 180 and 300"
        )
    return value


@contextmanager
def compose_ci_execution(
    config: ResolvedControllerSettings,
    *,
    checks: ICiChecksReader | None = None,
    environ: Mapping[str, str] | None = None,
) -> Iterator[ReconcileCiUseCase]:
    """Build the CI use case once and own its dependency lifetime."""
    installation_id, checks = _controller_checks(config.controller, checks)
    interval = _resolve_pr_reconciliation_interval(environ)
    extra_kwargs: dict[str, float] = {}
    if interval is not None:
        extra_kwargs["pr_reconciliation_interval_seconds"] = interval
    with PostgresFactory.open(config.app_config) as factory:
        yield create_ci_reconcile_use_case(
            factory,
            checks,
            installation_id=installation_id,
            **extra_kwargs,
        )


def _controller_checks(
    gate: GitHubSettings, checks: ICiChecksReader | None
) -> tuple[int, ICiChecksReader]:
    """Validate the separate Controller App before opening the database."""
    if not isinstance(gate, GitHubSettings):
        raise InvalidApplicationRequestError(
            "typed Controller GitHub settings required"
        )
    app_id, installation_id, pem = gate.app_id, gate.installation_id, gate.pem

    if checks is None:
        request_json = GitHubClient().request_json
        token = ControllerAppToken(
            app_id=app_id,
            installation_id=installation_id,
            pem_path=pem,
            request_json=request_json,
        )
        checks = ControllerChecksClient(
            installation_id=installation_id,
            token_provider=token,
            request_json=request_json,
        )
    return installation_id, checks
