"""Layer: Composition
Responsibility: Assemble scoped PostgreSQL dependencies for MCP workflow tools.
Dependencies: Application use cases and PostgreSQL adapters.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from time import time
from uuid import uuid4

from agent_workflow.app_config import AppConfig
from agent_workflow.application.review.use_cases.claim_review import ClaimReviewUseCase
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextUseCase,
)
from agent_workflow.application.review.use_cases.get_review_result import (
    GetReviewResultUseCase,
)
from agent_workflow.application.review.use_cases.list_review_queue import (
    ListReviewQueueUseCase,
)
from agent_workflow.application.review.use_cases.submit_review import (
    SubmitReviewUseCase,
)
from agent_workflow.application.task.use_cases.create_task import CreateTaskUseCase
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    GetCoderAssignmentUseCase,
)
from agent_workflow.application.task.use_cases.get_task import GetTaskUseCase
from agent_workflow.application.task.use_cases.list_tasks import ListTasksUseCase
from agent_workflow.application.task.use_cases.reopen_blocked_task import (
    ReopenBlockedTaskUseCase,
)
from agent_workflow.application.task.use_cases.resume_task import ResumeTaskUseCase
from agent_workflow.application.task.use_cases.update_task import UpdateTaskUseCase
from agent_workflow.composition.review_deps import (
    create_get_review_context_use_case,
)
from agent_workflow.composition.task_handoff_deps import PostgresHandoffProvider
from agent_workflow.infrastructure.database.readers.dynamic_config_reader import (
    PostgresDynamicConfigReader,
)
from agent_workflow.infrastructure.database.readers.review_queue_reader import (
    PostgresReviewQueueReader,
)
from agent_workflow.infrastructure.database.readers.task_backlog_reader import (
    PostgresTaskBacklogReader,
)
from agent_workflow.infrastructure.database.repositories.review_lease_repository import (
    PostgresReviewLeaseRepository,
)
from agent_workflow.infrastructure.database.repositories.review_writes import (
    PostgresReviewWrites,
)
from agent_workflow.infrastructure.database.repositories.task_backlog_repository import (
    PostgresTaskBacklogRepository,
)
from agent_workflow.infrastructure.database.session_factory import PostgresFactory
from agent_workflow.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork


@contextmanager
def postgres_mcp_review_queue(
    app_config: AppConfig,
) -> Iterator[ListReviewQueueUseCase]:
    factory = PostgresFactory.open(app_config)
    try:
        with factory.get_scoped_session() as session:
            yield ListReviewQueueUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresReviewLeaseRepository(session),
                PostgresReviewQueueReader(session),
                require_ci=app_config.ci_gate_required,
                clock=time,
            )
    finally:
        factory.close()


@contextmanager
def postgres_mcp_review_reads(
    app_config: AppConfig,
) -> Iterator[tuple[GetReviewContextUseCase, GetReviewResultUseCase]]:
    factory = PostgresFactory.open(app_config)
    try:
        context = create_get_review_context_use_case(factory)
        yield context, GetReviewResultUseCase(context)
    finally:
        factory.close()


@contextmanager
def postgres_mcp_task_operations(
    app_config: AppConfig,
) -> Iterator[tuple[PostgresHandoffProvider, GetCoderAssignmentUseCase]]:
    factory = PostgresFactory.open(app_config)
    try:
        yield (
            PostgresHandoffProvider(factory),
            GetCoderAssignmentUseCase(create_get_review_context_use_case(factory)),
        )
    finally:
        factory.close()


@contextmanager
def postgres_mcp_review_writes(
    app_config: AppConfig,
) -> Iterator[tuple[ClaimReviewUseCase, SubmitReviewUseCase]]:
    with (
        PostgresFactory.open(app_config) as factory,
        factory.get_scoped_session() as session,
    ):
        uow = SqlAlchemyUnitOfWork(session)
        repository = PostgresReviewWrites(session)
        yield (
            ClaimReviewUseCase(
                uow,
                repository,
                clock=time,
                token=lambda: uuid4().hex,
                require_ci=app_config.ci_gate_required,
            ),
            SubmitReviewUseCase(
                uow,
                repository,
                clock=time,
                token=lambda: uuid4().hex,
                require_ci=app_config.ci_gate_required,
            ),
        )


@contextmanager
def postgres_mcp_task_backlog_writes(
    app_config: AppConfig,
) -> Iterator[tuple[CreateTaskUseCase, UpdateTaskUseCase]]:
    with (
        PostgresFactory.open(app_config) as factory,
        factory.get_scoped_session() as session,
    ):
        uow = SqlAlchemyUnitOfWork(session)
        repository = PostgresTaskBacklogRepository(session)
        agent_config_reader = PostgresDynamicConfigReader(session)
        yield (
            CreateTaskUseCase(
                uow,
                repository,
                clock=time,
                agent_config_reader=agent_config_reader,
            ),
            UpdateTaskUseCase(
                uow,
                repository,
                clock=time,
                agent_config_reader=agent_config_reader,
            ),
        )


@contextmanager
def postgres_mcp_task_backlog_reads(
    app_config: AppConfig,
) -> Iterator[ListTasksUseCase]:
    with (
        PostgresFactory.open(app_config) as factory,
        factory.get_scoped_session() as session,
    ):
        yield ListTasksUseCase(PostgresTaskBacklogReader(session))


@contextmanager
def postgres_mcp_task_backlog_get(
    app_config: AppConfig,
) -> Iterator[GetTaskUseCase]:
    with (
        PostgresFactory.open(app_config) as factory,
        factory.get_scoped_session() as session,
    ):
        yield GetTaskUseCase(PostgresTaskBacklogReader(session))


@contextmanager
def postgres_mcp_task_reopen(
    app_config: AppConfig,
) -> Iterator[ReopenBlockedTaskUseCase]:
    with (
        PostgresFactory.open(app_config) as factory,
        factory.get_scoped_session() as session,
    ):
        uow = SqlAlchemyUnitOfWork(session)
        repository = PostgresTaskBacklogRepository(session)
        yield ReopenBlockedTaskUseCase(uow, repository, clock=time)


@contextmanager
def postgres_mcp_task_resume(
    app_config: AppConfig,
) -> Iterator[ResumeTaskUseCase]:
    with (
        PostgresFactory.open(app_config) as factory,
        factory.get_scoped_session() as session,
    ):
        yield ResumeTaskUseCase(
            SqlAlchemyUnitOfWork(session),
            PostgresTaskBacklogRepository(session),
            clock=time,
        )
