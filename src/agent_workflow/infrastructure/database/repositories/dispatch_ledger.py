"""Layer: Infrastructure
Responsibility: Persist Dev/Code dispatch claims and runtime evidence in PostgreSQL.
Dependencies: Application ports, Domain rules, execution budget, and database adapters.
"""

import math
import re
import time
import uuid
from typing import Callable

from sqlalchemy import exists as sql_exists
from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session, aliased

from agent_workflow.application.dispatch.ports import (
    BlockedDispatchSummary,
    DispatchClaim,
    ExpiredActiveDispatch,
)
from agent_workflow.application.exceptions import (
    CorruptedPersistenceDataError,
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.budget import check_deadline
from agent_workflow.contracts.error_codes import (
    WorkflowErrorCode,
    classify_error_detail,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import DispatchStatus, WorkflowStatus
from agent_workflow.domain.task.backlog import (
    decode_stored_task_metadata,
    encode_stored_task_metadata,
)
from agent_workflow.domain.workflow_identity import REPOSITORY, validate_sha
from agent_workflow.infrastructure.database import transaction_options
from agent_workflow.infrastructure.database.json_schemas import (
    encode_inference_telemetry,
    encode_task_event_metadata,
)
from agent_workflow.infrastructure.database.lock_keys import (
    WORKFLOW_LOCK_NAMESPACE,
    TransactionLockDomain,
)
from agent_workflow.infrastructure.database.models import (
    AgentDispatch,
    AgentExecutionEvidence,
    Task,
    TaskDependency,
    TaskEvent,
)
from agent_workflow.infrastructure.database.session_factory import PostgresFactory
from agent_workflow.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork

_PRE_LAUNCH = "PRE_LAUNCH"
_PRE_LAUNCH_PREFIX = f"{_PRE_LAUNCH} | "
_BLOCKED = "Operator reconciliation required; do not retry automatically"
_VALID_ERROR_CODES = frozenset(code.value for code in WorkflowErrorCode)


def _resolve_error_code(
    error_code: str | WorkflowErrorCode | None,
    detail: str | None,
) -> str:
    if isinstance(error_code, WorkflowErrorCode):
        return error_code.value
    if isinstance(error_code, str):
        cleaned = error_code.strip()
        if cleaned in _VALID_ERROR_CODES:
            return cleaned
    return classify_error_detail(detail).code.value


def _is_pre_launch_detail(detail: object) -> bool:
    return detail == _PRE_LAUNCH or (
        isinstance(detail, str) and detail.startswith(_PRE_LAUNCH_PREFIX)
    )


def _project_claim(
    row: AgentDispatch, *, resume_mode: str | None = None
) -> DispatchClaim:
    task_id = row.task_id
    input_sha = row.input_sha
    round_number = row.round_number
    if (
        not isinstance(row.dispatch_id, str)
        or not isinstance(task_id, str)
        or not isinstance(input_sha, str)
        or type(round_number) is not int
        or not isinstance(row.deadline, (int, float))
        or isinstance(row.deadline, bool)
    ):
        raise CorruptedPersistenceDataError("invalid persisted dispatch claim")
    try:
        identity = DispatchIdentity(
            row.github_app_id,
            row.github_installation_id,
            row.github_app_slug,
            row.github_bot_id,
        )
    except BusinessRuleError:
        raise CorruptedPersistenceDataError(
            "invalid persisted dispatch identity"
        ) from None
    return DispatchClaim(
        dispatch_id=row.dispatch_id,
        task_id=task_id,
        input_sha=input_sha,
        deadline=float(row.deadline),
        round_number=round_number,
        identity=identity,
        resume_mode=resume_mode,
    )


class PostgresDispatchLedger:
    """Host-created ledger. Role and phase are trusted orchestration inputs."""

    def __init__(
        self,
        factory: PostgresFactory,
        *,
        role: str,
        phase: str,
        identity: DispatchIdentity,
        clock: Callable = time.time,
    ):
        if (role, phase) != ("dev", "code"):
            raise RuntimeAdmissionError("unsupported dispatch role or phase")
        if type(identity) is not DispatchIdentity:
            raise RuntimeAdmissionError("dispatch identity required")
        self.factory, self.role, self.phase, self.clock = factory, role, phase, clock
        self.identity = identity

    def _locked(self, session: Session, dispatch_id: str):
        return session.execute(
            select(AgentDispatch)
            .where(
                AgentDispatch.dispatch_id == dispatch_id,
                AgentDispatch.role == self.role,
                AgentDispatch.phase == self.phase,
            )
            .with_for_update()
        ).scalar_one_or_none()

    def needs_base_sha(self, task_ids: set[str] | None = None) -> bool:
        """Read-only check: whether slot is free and any READY eligible task has base_sha IS NULL."""
        if task_ids is not None and not task_ids:
            return False
        check_deadline()
        with (
            self.factory.get_scoped_session() as session,
            session.begin() as transaction,
        ):
            try:
                session.connection().execute(
                    text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY")
                )
                transaction_options.set_workflow_query_timeout(session)
                if session.execute(
                    select(AgentDispatch.dispatch_id).where(AgentDispatch.slot == 1)
                ).first():
                    return False
                dep_task = aliased(Task)
                unmet_dependency = (
                    select(TaskDependency.depends_on_task_id)
                    .outerjoin(
                        dep_task,
                        dep_task.task_id == TaskDependency.depends_on_task_id,
                    )
                    .where(
                        TaskDependency.task_id == Task.task_id,
                        or_(
                            dep_task.task_id.is_(None),
                            dep_task.status != WorkflowStatus.MERGED.value,
                        ),
                    )
                )
                query = select(Task.task_id).where(
                    Task.status == WorkflowStatus.READY.value,
                    Task.base_sha.is_(None),
                    Task.repository == REPOSITORY,
                    Task.completed_review_rounds < 2,
                    ~sql_exists(unmet_dependency),
                )
                if task_ids is not None:
                    query = query.where(Task.task_id.in_(task_ids))
                result = session.execute(query.limit(1)).first() is not None
                check_deadline()
                return result
            finally:
                if transaction.is_active:
                    transaction.rollback()

    def claim(
        self,
        task_ids: set[str] | None,
        timeout: int,
        *,
        track_pre_launch: bool = False,
        resolved_base_sha: str | None = None,
    ) -> DispatchClaim | None:
        if type(timeout) is not int or not 60 <= timeout <= 3600:
            raise InvalidApplicationRequestError(
                "runtime timeout must be 60..3600 seconds"
            )
        if task_ids is not None and not task_ids:
            return None
        with (
            self.factory.get_scoped_session() as session,
            SqlAlchemyUnitOfWork(session) as unit,
        ):
            # Serialize the empty-slot check across independent host connections.
            session.execute(
                text("SELECT pg_advisory_xact_lock(:namespace, :domain)"),
                {
                    "namespace": WORKFLOW_LOCK_NAMESPACE,
                    "domain": TransactionLockDomain.DISPATCH_CLAIM.value,
                },
            )
            if session.execute(
                select(AgentDispatch.dispatch_id).where(AgentDispatch.slot == 1)
            ).first():
                return None
            dep_task = aliased(Task)
            unmet_dependency = (
                select(TaskDependency.depends_on_task_id)
                .outerjoin(
                    dep_task, dep_task.task_id == TaskDependency.depends_on_task_id
                )
                .where(
                    TaskDependency.task_id == Task.task_id,
                    or_(
                        dep_task.task_id.is_(None),
                        dep_task.status != WorkflowStatus.MERGED.value,
                    ),
                )
            )
            query = select(Task).where(
                Task.status.in_(
                    [
                        WorkflowStatus.READY.value,
                        WorkflowStatus.CHANGES_REQUESTED.value,
                    ]
                ),
                Task.completed_review_rounds < 2,
                ~sql_exists(unmet_dependency),
            )
            if task_ids is not None:
                query = query.where(Task.task_id.in_(task_ids))
            candidates = session.execute(
                query.order_by(
                    Task.priority.asc(),
                    Task.created_at.asc(),
                    Task.task_id.asc(),
                ).with_for_update()
            ).scalars()
            for task in candidates:
                if task.repository != REPOSITORY:
                    continue
                auto_resolved_base_sha: str | None = None
                if task.base_sha is None:
                    if (
                        task.status != WorkflowStatus.READY.value
                        or resolved_base_sha is None
                    ):
                        raise RuntimeAdmissionError(
                            "READY task requires resolved base_sha at dispatch claim"
                        )
                    validate_sha(resolved_base_sha)
                    auto_resolved_base_sha = resolved_base_sha
                sha = task.current_head_sha or task.base_sha or auto_resolved_base_sha
                validate_sha(sha)
                round_number = task.completed_review_rounds
                history = (
                    session.execute(
                        select(AgentDispatch).where(
                            AgentDispatch.task_id == task.task_id,
                            AgentDispatch.role == self.role,
                            AgentDispatch.phase == self.phase,
                        )
                    )
                    .scalars()
                    .all()
                )
                if not history and (
                    task.current_head_sha is not None or round_number > 0
                ):
                    raise RuntimeAdmissionError(
                        "corrective dispatch lacks verified identity binding"
                    )
                for previous in history:
                    if _project_claim(previous).identity != self.identity:
                        raise RuntimeAdmissionError(
                            "dispatch identity conflicts with task history"
                        )
                evidence_exists = sql_exists(
                    select(AgentExecutionEvidence.dispatch_id).where(
                        AgentExecutionEvidence.dispatch_id == AgentDispatch.dispatch_id
                    )
                )
                blocking_replay = session.execute(
                    select(AgentDispatch.dispatch_id).where(
                        AgentDispatch.task_id == task.task_id,
                        AgentDispatch.round_number == round_number,
                        AgentDispatch.input_sha == sha,
                        or_(
                            AgentDispatch.status != DispatchStatus.ACKNOWLEDGED.value,
                            AgentDispatch.result_sha.is_not(None),
                            evidence_exists,
                        ),
                    )
                ).first()
                if blocking_replay:
                    continue
                dispatch = AgentDispatch(
                    github_app_id=self.identity.app_id,
                    github_installation_id=self.identity.installation_id,
                    github_app_slug=self.identity.app_slug,
                    github_bot_id=self.identity.bot_id,
                    dispatch_id=uuid.uuid4().hex,
                    role=self.role,
                    phase=self.phase,
                    subject_type="task",
                    subject_id=task.task_id,
                    subject_version=f"{round_number}:{sha}",
                    task_id=task.task_id,
                    round_number=round_number,
                    input_sha=sha,
                    status=DispatchStatus.ACTIVE.value,
                    slot=1,
                    deadline=self.clock() + timeout,
                    detail=_PRE_LAUNCH if track_pre_launch else "",
                )
                session.add(dispatch)
                now = self.clock()
                previous_status = task.status
                if auto_resolved_base_sha is not None:
                    task.base_sha = auto_resolved_base_sha
                    session.add(
                        TaskEvent(
                            task_id=task.task_id,
                            previous_status=previous_status,
                            next_status=WorkflowStatus.IN_PROGRESS,
                            action="BASE_SHA_AUTO_RESOLVED",
                            sha=auto_resolved_base_sha,
                            timestamp=now,
                            metadata_text=encode_task_event_metadata({}),
                        )
                    )
                task.status = WorkflowStatus.IN_PROGRESS
                task.updated_at = now
                session.flush()
                try:
                    task_metadata, resume_mode = decode_stored_task_metadata(
                        task.metadata_text, summary=True
                    )
                except BusinessRuleError:
                    raise CorruptedPersistenceDataError(
                        "invalid persisted task metadata"
                    ) from None
                if resume_mode is not None:
                    task.metadata_text = encode_stored_task_metadata(
                        task_metadata, None
                    )
                claim = _project_claim(dispatch, resume_mode=resume_mode)
                unit.commit()
                return claim
        return None

    def is_pre_launch(self, dispatch_id: str) -> bool:
        """Read persisted pre-launch evidence without committing a transaction."""
        check_deadline()
        with (
            self.factory.get_scoped_session() as session,
            session.begin() as transaction,
        ):
            try:
                session.connection().execute(
                    text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY")
                )
                transaction_options.set_workflow_query_timeout(session)
                result = (
                    session.execute(
                        select(AgentDispatch.dispatch_id).where(
                            AgentDispatch.dispatch_id == dispatch_id,
                            AgentDispatch.role == self.role,
                            AgentDispatch.phase == self.phase,
                            AgentDispatch.slot == 1,
                            or_(
                                AgentDispatch.detail == _PRE_LAUNCH,
                                AgentDispatch.detail.startswith(
                                    _PRE_LAUNCH_PREFIX, autoescape=True
                                ),
                            ),
                        )
                    ).first()
                    is not None
                )
                check_deadline()
            finally:
                if transaction.is_active:
                    transaction.rollback()
        check_deadline()
        return result

    def retire_pre_launch(self, dispatch_id: str) -> None:
        with (
            self.factory.get_scoped_session() as session,
            SqlAlchemyUnitOfWork(session) as unit,
        ):
            row = self._locked(session, dispatch_id)
            if row is not None and row.slot == 1 and _is_pre_launch_detail(row.detail):
                if row.status != DispatchStatus.ACTIVE.value:
                    raise BusinessRuleError(
                        "could not retire dispatch pre-launch evidence"
                    )
                row.detail = ""
                session.flush()
                unit.commit()

    def record_runtime_evidence(
        self,
        dispatch_id: str,
        task_id: str,
        input_sha: str,
        runtime_name: str,
        declared_version: str,
        image_id: str | None,
        telemetry: str,
        tested_digest: str,
        published_head_sha: str,
    ) -> None:
        validate_sha(input_sha)
        validate_sha(published_head_sha)
        if (
            not re.fullmatch(r"[0-9a-f]{32}", dispatch_id)
            or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", runtime_name)
            or not isinstance(declared_version, str)
            or not declared_version.strip()
            or (
                image_id is not None
                and not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id)
            )
            or telemetry != "UNVERIFIED"
            or not re.fullmatch(r"[a-f0-9]{64}", tested_digest)
        ):
            raise RuntimeContractError("invalid runtime evidence")
        with (
            self.factory.get_scoped_session() as session,
            SqlAlchemyUnitOfWork(session) as unit,
        ):
            row = self._locked(session, dispatch_id)
            if (
                row is None
                or row.slot != 1
                or row.status != DispatchStatus.ACTIVE.value
                or row.task_id != task_id
                or row.input_sha != input_sha
            ):
                raise RuntimeContractError(
                    "runtime evidence has no active matching dispatch"
                )
            session.add(
                AgentExecutionEvidence(
                    dispatch_id=dispatch_id,
                    evidence_kind="dev_runtime",
                    trusted_writer="host",
                    task_id=task_id,
                    input_sha=input_sha,
                    runtime_name=runtime_name,
                    declared_runtime_version=declared_version,
                    observed_image_id=image_id,
                    inference_telemetry=encode_inference_telemetry(telemetry),
                    tested_digest=tested_digest,
                    published_head_sha=published_head_sha,
                    recorded_at=self.clock(),
                )
            )
            session.flush()
            unit.commit()

    def record_publish_retry_evidence(
        self, dispatch_id: str, task_id: str, input_sha: str, published_head_sha: str
    ) -> None:
        validate_sha(input_sha)
        validate_sha(published_head_sha)
        if published_head_sha != input_sha:
            raise RuntimeContractError("publish retry changed the tested HEAD")
        with (
            self.factory.get_scoped_session() as session,
            SqlAlchemyUnitOfWork(session) as unit,
        ):
            row = self._locked(session, dispatch_id)
            if (
                row is None
                or row.slot != 1
                or row.status != DispatchStatus.ACTIVE.value
                or row.task_id != task_id
                or row.input_sha != input_sha
            ):
                raise RuntimeContractError(
                    "publish retry evidence has no active matching dispatch"
                )
            prior = session.execute(
                select(AgentExecutionEvidence)
                .where(
                    AgentExecutionEvidence.task_id == task_id,
                    AgentExecutionEvidence.evidence_kind == "dev_runtime",
                    AgentExecutionEvidence.trusted_writer == "host",
                    AgentExecutionEvidence.published_head_sha == input_sha,
                )
                .order_by(AgentExecutionEvidence.recorded_at.desc())
                .limit(1)
            ).scalar_one_or_none()
            if prior is None or not prior.tested_digest:
                raise RuntimeContractError(
                    "publish retry requires prior host test evidence for exact HEAD"
                )
            session.add(
                AgentExecutionEvidence(
                    dispatch_id=dispatch_id,
                    evidence_kind="dev_runtime",
                    trusted_writer="host",
                    task_id=task_id,
                    input_sha=input_sha,
                    runtime_name=prior.runtime_name,
                    declared_runtime_version=prior.declared_runtime_version,
                    observed_image_id=prior.observed_image_id,
                    inference_telemetry=encode_inference_telemetry("UNVERIFIED"),
                    tested_digest=prior.tested_digest,
                    published_head_sha=published_head_sha,
                    recorded_at=self.clock(),
                )
            )
            session.flush()
            unit.commit()

    def finish(self, dispatch_id: str, sha: str) -> None:
        validate_sha(sha)
        with (
            self.factory.get_scoped_session() as session,
            SqlAlchemyUnitOfWork(session) as unit,
        ):
            row = self._locked(session, dispatch_id)
            if (
                row is None
                or row.status != DispatchStatus.ACTIVE.value
                or row.slot != 1
            ):
                raise BusinessRuleError("dispatch lease lost")
            evidence = session.get(AgentExecutionEvidence, dispatch_id)
            if evidence is None:
                raise BusinessRuleError(
                    "runtime evidence required before dispatch completion"
                )
            if (
                evidence.evidence_kind,
                evidence.trusted_writer,
                evidence.task_id,
                evidence.input_sha,
            ) != ("dev_runtime", "host", row.task_id, row.input_sha):
                raise CorruptedPersistenceDataError(
                    "runtime evidence identity mismatch"
                )
            if evidence.published_head_sha != sha:
                raise RuntimeContractError("runtime evidence HEAD mismatch")
            row.status, row.slot, row.result_sha = DispatchStatus.DONE.value, None, sha
            session.flush()
            unit.commit()

    def block(
        self,
        dispatch_id: str,
        detail: str | None = None,
        *,
        pre_publish: bool = False,
        error_code: str | WorkflowErrorCode | None = None,
    ) -> None:
        with (
            self.factory.get_scoped_session() as session,
            SqlAlchemyUnitOfWork(session) as unit,
        ):
            row = self._locked(session, dispatch_id)
            if row is not None and row.slot == 1:
                task_id = getattr(row, "task_id", None)
                task = None
                if task_id is not None:
                    task = session.execute(
                        select(Task).where(Task.task_id == task_id).with_for_update()
                    ).scalar_one_or_none()
                    if task is None:
                        raise RuntimeContractError("dispatch task state changed")
                if pre_publish:
                    row.status = DispatchStatus.PRE_PUBLISH_BLOCKED.value
                    row.slot = None
                else:
                    row.status = DispatchStatus.BLOCKED.value
                if task is not None and task.status == WorkflowStatus.IN_PROGRESS:
                    task.status = WorkflowStatus.BLOCKED
                    task.updated_at = self.clock()
                    session.add(
                        TaskEvent(
                            task_id=task.task_id,
                            previous_status=WorkflowStatus.IN_PROGRESS,
                            next_status=WorkflowStatus.BLOCKED,
                            action="DEV_DISPATCH_BLOCKED",
                            sha=task.current_head_sha,
                            timestamp=task.updated_at,
                            metadata_text=encode_task_event_metadata({}),
                        )
                    )
                cleaned = " ".join(detail.split()) if isinstance(detail, str) else ""
                if _is_pre_launch_detail(row.detail):
                    if cleaned:
                        max_detail = 500 - len(_PRE_LAUNCH_PREFIX) - len(_BLOCKED) - 3
                        row.detail = (
                            f"{_PRE_LAUNCH_PREFIX}{cleaned[:max_detail]} | {_BLOCKED}"
                        )
                elif cleaned:
                    max_detail = 500 - len(_BLOCKED) - 3
                    row.detail = f"{cleaned[:max_detail]} | {_BLOCKED}"
                else:
                    row.detail = _BLOCKED
                row.error_code = _resolve_error_code(error_code, detail)
                if session.is_modified(row):
                    session.flush()
                    unit.commit()

    def escalate_local_test_failure(
        self,
        dispatch_id: str,
        task_id: str,
        detail: str,
        *,
        error_code: str | WorkflowErrorCode | None = None,
    ) -> None:
        """Atomically escalate a task and release its exhausted test dispatch slot."""
        cleaned = " ".join(detail.split())[:400]
        with (
            self.factory.get_scoped_session() as session,
            SqlAlchemyUnitOfWork(session) as unit,
        ):
            row = self._locked(session, dispatch_id)
            task = session.execute(
                select(Task).where(Task.task_id == task_id).with_for_update()
            ).scalar_one_or_none()
            if row is None or row.task_id != task_id or row.slot != 1 or task is None:
                raise RuntimeContractError("dispatch escalation state changed")
            if task.status not in (
                WorkflowStatus.READY,
                WorkflowStatus.CHANGES_REQUESTED,
                WorkflowStatus.IN_PROGRESS,
            ):
                raise RuntimeContractError("task escalation state changed")
            previous_status = task.status
            task.status = WorkflowStatus.ESCALATED
            task.updated_at = time.time()
            session.add(
                TaskEvent(
                    task_id=task_id,
                    previous_status=previous_status,
                    next_status=WorkflowStatus.ESCALATED,
                    action="LOCAL_TEST_RETRY_EXHAUSTED",
                    sha=task.current_head_sha,
                    timestamp=task.updated_at,
                    metadata_text=encode_task_event_metadata({}),
                )
            )
            row.status = DispatchStatus.PRE_PUBLISH_BLOCKED.value
            row.slot = None
            row.detail = f"{cleaned} | {_BLOCKED}"[:500]
            row.error_code = _resolve_error_code(error_code, detail)
            session.flush()
            unit.commit()

    def list_blocked_dispatches(
        self, task_ids: set[str] | None = None
    ) -> tuple[BlockedDispatchSummary, ...]:
        """Return unacknowledged BLOCKED / PRE_PUBLISH_BLOCKED dispatches without secrets."""
        if task_ids is not None and not task_ids:
            return ()
        check_deadline()
        with (
            self.factory.get_scoped_session() as session,
            session.begin() as transaction,
        ):
            try:
                session.connection().execute(
                    text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY")
                )
                transaction_options.set_workflow_query_timeout(session)
                query = select(
                    AgentDispatch.dispatch_id,
                    AgentDispatch.task_id,
                    AgentDispatch.status,
                    AgentDispatch.slot,
                ).where(
                    AgentDispatch.role == self.role,
                    AgentDispatch.phase == self.phase,
                    AgentDispatch.status.in_(
                        (
                            DispatchStatus.BLOCKED.value,
                            DispatchStatus.PRE_PUBLISH_BLOCKED.value,
                        )
                    ),
                    AgentDispatch.task_id.is_not(None),
                )
                if task_ids is not None:
                    query = query.where(AgentDispatch.task_id.in_(task_ids))
                rows = session.execute(
                    query.order_by(
                        AgentDispatch.task_id.asc(),
                        AgentDispatch.dispatch_id.asc(),
                    ).limit(100)
                ).all()
                check_deadline()
            finally:
                if transaction.is_active:
                    transaction.rollback()
        check_deadline()
        return tuple(
            BlockedDispatchSummary(
                dispatch_id=row.dispatch_id,
                task_id=row.task_id,
                status=row.status,
                slot=row.slot,
            )
            for row in rows
        )

    def list_expired_active(
        self, *, now: float, grace_seconds: float
    ) -> tuple[ExpiredActiveDispatch, ...]:
        """Read expired active claims; callers must confirm worker absence."""
        if (
            isinstance(now, bool)
            or not isinstance(now, (int, float))
            or not math.isfinite(now)
            or not isinstance(grace_seconds, (int, float))
            or isinstance(grace_seconds, bool)
            or not math.isfinite(grace_seconds)
            or grace_seconds < 0
        ):
            raise InvalidApplicationRequestError("invalid dispatch recovery cutoff")
        cutoff = float(now) - float(grace_seconds)
        check_deadline()
        with (
            self.factory.get_scoped_session() as session,
            session.begin() as transaction,
        ):
            try:
                if session.bind.dialect.name == "postgresql":
                    session.connection().execute(
                        text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY")
                    )
                transaction_options.set_workflow_query_timeout(session)
                rows = session.execute(
                    select(
                        AgentDispatch.dispatch_id,
                        AgentDispatch.task_id,
                        AgentDispatch.deadline,
                    )
                    .where(
                        AgentDispatch.role == self.role,
                        AgentDispatch.phase == self.phase,
                        AgentDispatch.status == DispatchStatus.ACTIVE.value,
                        AgentDispatch.slot == 1,
                        AgentDispatch.deadline <= cutoff,
                        AgentDispatch.task_id.is_not(None),
                    )
                    .order_by(
                        AgentDispatch.deadline.asc(), AgentDispatch.dispatch_id.asc()
                    )
                    .limit(100)
                ).all()
                check_deadline()
            finally:
                if transaction.is_active:
                    transaction.rollback()
        check_deadline()
        return tuple(
            ExpiredActiveDispatch(
                dispatch_id=row.dispatch_id,
                task_id=row.task_id,
                deadline=float(row.deadline),
            )
            for row in rows
        )

    def recover_expired(
        self, dispatch_id: str, *, now: float, grace_seconds: float
    ) -> str | None:
        """Atomically block a still-expired claim and synchronize its task."""
        if (
            not isinstance(dispatch_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", dispatch_id)
            or isinstance(now, bool)
            or not isinstance(now, (int, float))
            or not math.isfinite(now)
            or isinstance(grace_seconds, bool)
            or not isinstance(grace_seconds, (int, float))
            or not math.isfinite(grace_seconds)
            or grace_seconds < 0
        ):
            raise InvalidApplicationRequestError("invalid dispatch recovery request")
        cutoff = float(now) - float(grace_seconds)
        with (
            self.factory.get_scoped_session() as session,
            SqlAlchemyUnitOfWork(session) as unit,
        ):
            row = self._locked(session, dispatch_id)
            if (
                row is None
                or row.status != DispatchStatus.ACTIVE.value
                or row.slot != 1
                or row.deadline > cutoff
            ):
                return None
            task = session.execute(
                select(Task).where(Task.task_id == row.task_id).with_for_update()
            ).scalar_one_or_none()
            if task is None:
                raise RuntimeContractError("dispatch task state changed")
            pre_publish = _is_pre_launch_detail(row.detail)
            row.status = (
                DispatchStatus.PRE_PUBLISH_BLOCKED.value
                if pre_publish
                else DispatchStatus.BLOCKED.value
            )
            row.slot = None if pre_publish else 1
            row.detail = f"{row.detail} | {_BLOCKED}"[:500] if pre_publish else _BLOCKED
            row.error_code = WorkflowErrorCode.ORPHAN_DISPATCH_EXPIRED.value
            if task.status != WorkflowStatus.BLOCKED:
                previous_status = task.status
                task.status = WorkflowStatus.BLOCKED
                task.updated_at = float(now)
                session.add(
                    TaskEvent(
                        task_id=task.task_id,
                        previous_status=previous_status,
                        next_status=WorkflowStatus.BLOCKED,
                        action="ORPHAN_DISPATCH_RECOVERED",
                        sha=task.current_head_sha,
                        timestamp=task.updated_at,
                        metadata_text=encode_task_event_metadata({}),
                    )
                )
            session.flush()
            unit.commit()
            return row.status

    def acknowledge(self, dispatch_id: str) -> None:
        """Called only after operator reconciliation of external effects."""
        with (
            self.factory.get_scoped_session() as session,
            SqlAlchemyUnitOfWork(session) as unit,
        ):
            row = self._locked(session, dispatch_id)
            if row is None or row.slot != 1:
                raise BusinessRuleError("unknown active dispatch")
            task_id = getattr(row, "task_id", None)
            if task_id is not None and row.result_sha is None:
                task = session.execute(
                    select(Task).where(Task.task_id == task_id).with_for_update()
                ).scalar_one_or_none()
                if task is not None and task.status == WorkflowStatus.BLOCKED:
                    restored_status = (
                        WorkflowStatus.CHANGES_REQUESTED
                        if task.current_head_sha is not None
                        else WorkflowStatus.READY
                    )
                    task.status = restored_status
                    task.updated_at = self.clock()
                    session.add(
                        TaskEvent(
                            task_id=task.task_id,
                            previous_status=WorkflowStatus.BLOCKED,
                            next_status=restored_status,
                            action="DEV_DISPATCH_ACKNOWLEDGED",
                            sha=task.current_head_sha,
                            timestamp=task.updated_at,
                            metadata_text=encode_task_event_metadata({}),
                        )
                    )
            row.status, row.slot = DispatchStatus.ACKNOWLEDGED.value, None
            if _is_pre_launch_detail(row.detail):
                row.detail = ""
            session.flush()
            unit.commit()
