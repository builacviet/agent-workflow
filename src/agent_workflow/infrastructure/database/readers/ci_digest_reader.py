"""Layer: Infrastructure
Responsibility: Read persisted exact-HEAD CI digest for a task in a READ ONLY transaction.
Dependencies: Application review bundle DTOs, PostgreSQL models and SQLAlchemy Session.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from agent_workflow.application.exceptions import PersistenceUnavailableError
from agent_workflow.application.review.bundle import CiDigest
from agent_workflow.infrastructure.database import transaction_options
from agent_workflow.infrastructure.database.models import CIObservation, CITask

SessionScope = Callable[[], AbstractContextManager[Session]]


class SqlAlchemyCiDigestReader:
    """Materialize a bounded exact-HEAD CI summary with no raw logs."""

    def __init__(self, session_scope: SessionScope) -> None:
        self._session_scope = session_scope

    def read(self, task_id: str, head_sha: str) -> CiDigest | None:
        try:
            with self._session_scope() as session:
                with session.begin() as transaction:
                    try:
                        transaction_options.set_repository_transaction_options(
                            session.connection(), read_only=True
                        )
                        ci_task = session.scalar(
                            select(CITask).where(
                                CITask.task_id == task_id,
                                CITask.head_sha == head_sha,
                            )
                        )
                        if ci_task is None:
                            return None
                        observation = session.scalar(
                            select(CIObservation)
                            .where(
                                CIObservation.task_id == task_id,
                                CIObservation.head_sha == head_sha,
                            )
                            .order_by(CIObservation.id.desc())
                            .limit(1)
                        )
                        return CiDigest(
                            verdict=ci_task.verdict,
                            tested_sha=ci_task.head_sha,
                            check_name=(
                                observation.reason if observation is not None else None
                            ),
                            workflow_run_id=(
                                observation.workflow_run_id
                                if observation is not None
                                else None
                            ),
                            run_attempt=(
                                observation.run_attempt
                                if observation is not None
                                else None
                            ),
                        )
                    finally:
                        if transaction.is_active:
                            transaction.rollback()
        except SQLAlchemyError:
            raise PersistenceUnavailableError(
                "PostgreSQL CI digest read failed"
            ) from None
