"""ORM/SQLite tests for QUEUED authorization and dependency-merge promotion."""

from __future__ import annotations

import json
from contextlib import contextmanager
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session

from agent_workflow.application.ci.use_cases.reconcile_ci import ReconcileCiUseCase
from agent_workflow.application.ci.use_cases.record_ci_evidence import (
    RecordCiEvidenceUseCase,
)
from agent_workflow.application.task.backlog_dtos import (
    CreateTaskInput,
    UpdateTaskInput,
)
from agent_workflow.application.task.use_cases.create_task import CreateTaskUseCase
from agent_workflow.application.task.use_cases.update_task import UpdateTaskUseCase
from agent_workflow.domain.ci_evidence import PrClosureTarget
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.infrastructure.database.models import (
    Base,
    CITask,
    ReviewAttempt,
    Task,
    TaskDependency,
    TaskEvent,
)
from agent_workflow.infrastructure.database.repositories.ci_state_repository import (
    SqlAlchemyCiStateRepository,
)
from agent_workflow.infrastructure.database.repositories.task_backlog_repository import (
    PostgresTaskBacklogRepository,
)

REPO = "builacviet/agent-workflow"
BASE_SHA = "1" * 40
HEAD_A = "2" * 40
HEAD_B = "3" * 40
MERGE_SHA_A = "4" * 40
MERGE_SHA_B = "5" * 40


@contextmanager
def _sqlite_session():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_conn, _record):
        dbapi_conn.create_function("pg_advisory_xact_lock", 2, lambda *_: None)
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(
        engine,
        tables=[
            Task.__table__,
            TaskDependency.__table__,
            CITask.__table__,
            ReviewAttempt.__table__,
        ],
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE agent_dispatches (dispatch_id TEXT PRIMARY KEY, status TEXT)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE task_events ("
                "event_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "task_id TEXT NOT NULL REFERENCES tasks(task_id), "
                "previous_status TEXT, "
                "next_status TEXT NOT NULL, "
                "action TEXT NOT NULL, "
                "sha TEXT, "
                "timestamp REAL NOT NULL, "
                "metadata TEXT NOT NULL"
                ")"
            )
        )
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


class _SqliteUoW:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._committed = False

    def __enter__(self) -> _SqliteUoW:
        self._committed = False
        return self

    def __exit__(self, exc_type, _exc, _tb) -> None:
        if exc_type is not None or not self._committed:
            self._session.rollback()

    def commit(self) -> None:
        self._session.commit()
        self._committed = True

    def rollback(self) -> None:
        self._session.rollback()


class _NoLockBacklogRepo(PostgresTaskBacklogRepository):
    def acquire_backlog_lock(self) -> None:
        return None


def _seed_approved_parent(
    session: Session, task_id: str, branch: str, pr_number: int, head_sha: str
) -> None:
    session.add(
        Task(
            task_id=task_id,
            metadata_text="{}",
            repository=REPO,
            branch=branch,
            base_sha=BASE_SHA,
            current_head_sha=head_sha,
            requested_effort="medium",
            require_verified_effort=1,
            status=WorkflowStatus.APPROVED.value,
            priority=100,
            created_at=1.0,
            updated_at=1.0,
        )
    )
    session.flush()
    session.add(
        CITask(
            task_id=task_id,
            pr_number=pr_number,
            head_sha=head_sha,
            verdict="SUCCESS",
        )
    )
    session.commit()


def test_orm_queued_children_promote_atomically_across_single_and_multi_deps():
    with _sqlite_session() as session:
        _seed_approved_parent(session, "PARENT-A", "codex/parent-a", 10, HEAD_A)
        _seed_approved_parent(session, "PARENT-B", "codex/parent-b", 11, HEAD_B)

        uow = _SqliteUoW(session)
        backlog_repo = _NoLockBacklogRepo(session)
        create_uc = CreateTaskUseCase(uow, backlog_repo, clock=lambda: 10.0)
        update_uc = UpdateTaskUseCase(uow, backlog_repo, clock=lambda: 20.0)

        # Child created directly with authorize=True -> QUEUED with base_sha=None.
        c1 = create_uc.execute(
            CreateTaskInput(
                task_id="CHILD-1",
                title="Child 1",
                description="Single dependency child",
                acceptance_criteria=("AC-1",),
                definition_of_done="Done",
                repository=REPO,
                requested_effort="medium",
                risk_level="medium",
                require_verified_effort=True,
                context_paths=("src/agent_workflow/domain/states.py",),
                depends_on=("PARENT-A",),
                branch="codex/child-1",
                base_sha=None,
                authorize=True,
            )
        )
        assert c1.status == WorkflowStatus.QUEUED
        assert c1.base_sha is None

        # Child updated from DRAFT with authorize=True and multi-dependency -> QUEUED.
        create_uc.execute(
            CreateTaskInput(
                task_id="CHILD-2",
                title="Child 2",
                description="Multi dependency child",
                acceptance_criteria=("AC-1",),
                definition_of_done="Done",
                repository=REPO,
                requested_effort="medium",
                risk_level="medium",
                require_verified_effort=True,
                context_paths=("src/agent_workflow/domain/states.py",),
                depends_on=("PARENT-A", "PARENT-B"),
            )
        )
        c2 = update_uc.execute(
            UpdateTaskInput(
                task_id="CHILD-2",
                branch="codex/child-2",
                base_sha=None,
                authorize=True,
            )
        )
        assert c2.status == WorkflowStatus.QUEUED

        # Second QUEUED child (lexicographically first) and a DRAFT sibling depending on PARENT-A.
        c0 = create_uc.execute(
            CreateTaskInput(
                task_id="CHILD-0",
                title="Child 0",
                description="Second single dependency child",
                acceptance_criteria=("AC-1",),
                definition_of_done="Done",
                repository=REPO,
                requested_effort="medium",
                risk_level="medium",
                require_verified_effort=True,
                context_paths=("src/agent_workflow/domain/states.py",),
                depends_on=("PARENT-A",),
                branch="codex/child-0",
                base_sha=None,
                authorize=True,
            )
        )
        assert c0.status == WorkflowStatus.QUEUED
        draft_child = create_uc.execute(
            CreateTaskInput(
                task_id="CHILD-DRAFT",
                title="Child Draft",
                description="Un-authorized draft child",
                acceptance_criteria=("AC-1",),
                definition_of_done="Done",
                repository=REPO,
                requested_effort="medium",
                risk_level="medium",
                require_verified_effort=True,
                context_paths=("src/agent_workflow/domain/states.py",),
                depends_on=("PARENT-A",),
            )
        )
        assert draft_child.status == WorkflowStatus.DRAFT

        @contextmanager
        def ci_scope():
            yield _SqliteUoW(session), SqlAlchemyCiStateRepository(session)

        recorder = RecordCiEvidenceUseCase(ci_scope)

        # Merge PARENT-A: CHILD-0 & CHILD-1 promote with MERGE_SHA_A in task_id order; CHILD-2 stays QUEUED; CHILD-DRAFT stays DRAFT.
        assert recorder.record_pr_closure(
            PrClosureTarget("PARENT-A", 10, HEAD_A, "codex/parent-a"),
            WorkflowStatus.MERGED,
            merge_commit_sha=MERGE_SHA_A,
        )
        session.expire_all()
        child0_row = session.get(Task, "CHILD-0")
        child1_row = session.get(Task, "CHILD-1")
        child2_row = session.get(Task, "CHILD-2")
        draft_row = session.get(Task, "CHILD-DRAFT")
        assert (
            child0_row is not None
            and child1_row is not None
            and child2_row is not None
            and draft_row is not None
        )
        assert child0_row.status == WorkflowStatus.AWAITING_HANDOFF
        assert child0_row.base_sha == MERGE_SHA_A
        assert child1_row.status == WorkflowStatus.AWAITING_HANDOFF
        assert child1_row.base_sha == MERGE_SHA_A
        assert child2_row.status == WorkflowStatus.QUEUED
        assert child2_row.base_sha is None
        assert draft_row.status == WorkflowStatus.DRAFT
        assert draft_row.base_sha is None

        promoted_order = list(
            session.scalars(
                select(TaskEvent.task_id)
                .where(
                    TaskEvent.action == "TASK_PROMOTED_FROM_QUEUED",
                    TaskEvent.sha == MERGE_SHA_A,
                )
                .order_by(TaskEvent.event_id.asc())
            )
        )
        assert promoted_order == ["CHILD-0", "CHILD-1"]

        # Replaying PARENT-A closure is idempotent and does not duplicate events.
        assert recorder.record_pr_closure(
            PrClosureTarget("PARENT-A", 10, HEAD_A, "codex/parent-a"),
            WorkflowStatus.MERGED,
            merge_commit_sha=MERGE_SHA_A,
        )

        # Merge PARENT-B: CHILD-2 now has all deps MERGED and promotes with MERGE_SHA_B.
        assert recorder.record_pr_closure(
            PrClosureTarget("PARENT-B", 11, HEAD_B, "codex/parent-b"),
            WorkflowStatus.MERGED,
            merge_commit_sha=MERGE_SHA_B,
        )
        session.expire_all()
        child2_row = session.get(Task, "CHILD-2")
        assert child2_row is not None
        assert child2_row.status == WorkflowStatus.AWAITING_HANDOFF
        assert child2_row.base_sha == MERGE_SHA_B

        for cid, expected_sha in (("CHILD-1", MERGE_SHA_A), ("CHILD-2", MERGE_SHA_B)):
            events = session.execute(
                select(
                    TaskEvent.previous_status,
                    TaskEvent.next_status,
                    TaskEvent.action,
                    TaskEvent.sha,
                ).where(
                    TaskEvent.task_id == cid,
                    TaskEvent.action == "TASK_PROMOTED_FROM_QUEUED",
                )
            ).all()
            assert events == [
                (
                    "QUEUED",
                    "AWAITING_HANDOFF",
                    "TASK_PROMOTED_FROM_QUEUED",
                    expected_sha,
                )
            ]


def test_orm_cancelled_parent_keeps_queued_child_and_missing_merge_sha_fails_closed():
    with _sqlite_session() as session:
        _seed_approved_parent(session, "PARENT-C", "codex/parent-c", 12, HEAD_A)

        uow = _SqliteUoW(session)
        backlog_repo = _NoLockBacklogRepo(session)
        CreateTaskUseCase(uow, backlog_repo, clock=lambda: 10.0).execute(
            CreateTaskInput(
                task_id="CHILD-C",
                title="Child C",
                description="Depends on PARENT-C",
                acceptance_criteria=("AC-1",),
                definition_of_done="Done",
                repository=REPO,
                requested_effort="medium",
                risk_level="medium",
                require_verified_effort=True,
                context_paths=("src/agent_workflow/domain/states.py",),
                depends_on=("PARENT-C",),
                branch="codex/child-c",
                base_sha=None,
                authorize=True,
            )
        )

        @contextmanager
        def ci_scope():
            yield _SqliteUoW(session), SqlAlchemyCiStateRepository(session)

        recorder = RecordCiEvidenceUseCase(ci_scope)

        # Direct repository fail-closed on missing merge_commit_sha for MERGED.
        with pytest.raises(BusinessRuleError, match="merge_commit_sha"):
            SqlAlchemyCiStateRepository(session).record_pr_closure(
                PrClosureTarget("PARENT-C", 12, HEAD_A, "codex/parent-c"),
                WorkflowStatus.MERGED,
                merge_commit_sha=None,
            )

        # ReconcileCiUseCase fail-closed when GitHub API returns merged=True without merge_commit_sha.
        reader = Mock()
        reader.pending_events.return_value = []
        reader.tracked.return_value = ()
        reader.pr_closure_targets.side_effect = [
            (PrClosureTarget("PARENT-C", 12, HEAD_A, "codex/parent-c"),),
            (),
        ]
        checks = Mock(installation_id=17)
        checks.get_pull_request.return_value = {
            "number": 12,
            "state": "closed",
            "merged": True,
            "base": {"ref": "main", "repo": {"full_name": REPO}},
            "head": {
                "sha": HEAD_A,
                "ref": "codex/parent-c",
                "repo": {"full_name": REPO},
            },
        }
        leadership = Mock()

        @contextmanager
        def acquired_scope():
            yield

        leadership.acquired_scope.side_effect = acquired_scope
        reconcile_uc = ReconcileCiUseCase(
            reader,
            checks,
            recorder=recorder,
            acknowledger=Mock(),
            leadership=leadership,
            installation_id=17,
        )
        reconcile_uc.execute(startup=True)
        session.expire_all()
        assert session.get(Task, "PARENT-C").status == WorkflowStatus.APPROVED
        assert session.get(Task, "CHILD-C").status == WorkflowStatus.QUEUED

        # Now cancel PARENT-C -> CHILD-C remains QUEUED with base_sha=None.
        assert recorder.record_pr_closure(
            PrClosureTarget("PARENT-C", 12, HEAD_A, "codex/parent-c"),
            WorkflowStatus.CANCELLED,
        )
        session.expire_all()
        parent_row = session.get(Task, "PARENT-C")
        child_row = session.get(Task, "CHILD-C")
        assert parent_row is not None and child_row is not None
        assert parent_row.status == WorkflowStatus.CANCELLED
        assert child_row.status == WorkflowStatus.QUEUED
        assert child_row.base_sha is None
        assert (
            session.execute(
                select(TaskEvent).where(
                    TaskEvent.task_id == "CHILD-C",
                    TaskEvent.action == "TASK_PROMOTED_FROM_QUEUED",
                )
            ).all()
            == []
        )


def _queued(session, task_id, *, parent=None, priority=100, created=1.0):
    task = Task(
        task_id=task_id,
        metadata_text="{}",
        repository=REPO,
        branch=f"codex/{task_id.lower()}",
        base_sha=None,
        requested_effort="medium",
        require_verified_effort=1,
        status=WorkflowStatus.QUEUED,
        priority=priority,
        parent_task_id=parent,
        created_at=created,
        updated_at=created,
    )
    session.add(task)
    session.flush()
    return task


def test_ready_queue_child_group_precedes_independent_priority_and_promotes_one():
    with _sqlite_session() as session:
        parent = _queued(session, "P")
        parent.base_sha = BASE_SHA
        parent.status = WorkflowStatus.MERGED
        _queued(session, "B", priority=0)
        _queued(session, "A3", parent="P", priority=3)
        _queued(session, "A2", priority=2)
        _queued(session, "A1", parent="P", priority=1)
        session.add(TaskDependency(task_id="A2", depends_on_task_id="P"))
        session.commit()
        repo = SqlAlchemyCiStateRepository(session)
        for expected in ("A1", "A2", "A3", "B"):
            assert repo.has_ready_queued_task()
            assert repo.promote_ready_queued_task(MERGE_SHA_A) == expected
            session.commit()
            assert not repo.has_ready_queued_task()
            assert repo.promote_ready_queued_task(MERGE_SHA_B) is None
            row = session.get(Task, expected)
            assert row.base_sha == MERGE_SHA_A
            event_row = session.scalar(
                select(TaskEvent).where(TaskEvent.task_id == expected)
            )

            assert json.loads(event_row.metadata_text) == {
                "source": "watch_main_head",
                "branch": "main",
            }
            row.status = WorkflowStatus.MERGED
            session.commit()
        assert not repo.has_ready_queued_task()


@pytest.mark.parametrize(
    "blocker",
    [
        "AWAITING_HANDOFF",
        "READY_IN_REVIEW",
        "IN_REVIEW",
        "CHANGES_REQUESTED",
        "APPROVED",
        "dispatch",
        "dependency",
    ],
)
def test_ready_queue_slot_and_dependency_guards(blocker):
    with _sqlite_session() as session:
        _queued(session, "C")
        parent = _queued(session, "P")
        parent.base_sha = BASE_SHA
        parent.status = (
            WorkflowStatus.DRAFT if blocker in {"dispatch", "dependency"} else blocker
        )
        if blocker == "APPROVED":
            session.add(
                CITask(task_id="P", pr_number=77, head_sha=HEAD_A, verdict="SUCCESS")
            )
        elif blocker == "dispatch":
            session.execute(
                text("INSERT INTO agent_dispatches VALUES ('run', 'ACTIVE')")
            )
        elif blocker == "dependency":
            session.add(TaskDependency(task_id="C", depends_on_task_id="P"))
        session.commit()
        repo = SqlAlchemyCiStateRepository(session)
        assert not repo.has_ready_queued_task()
        assert repo.promote_ready_queued_task(MERGE_SHA_A) is None
        assert session.get(Task, "C").base_sha is None
        assert not list(session.scalars(select(TaskEvent)))


def test_ready_queue_sql_uses_postgres_task_lock_and_skip_locked():
    from sqlalchemy.dialects import postgresql

    query = SqlAlchemyCiStateRepository._ready_queued_query().with_for_update(
        of=Task, skip_locked=True
    )
    sql = str(query.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE OF tasks SKIP LOCKED" in sql
    assert "CASE WHEN" in sql


def test_ready_queue_ties_use_creation_time_then_task_id():
    with _sqlite_session() as session:
        _queued(session, "C", created=2)
        _queued(session, "B", created=1)
        _queued(session, "A", created=1)
        session.commit()
        repo = SqlAlchemyCiStateRepository(session)
        for expected in ("A", "B", "C"):
            assert repo.promote_ready_queued_task(MERGE_SHA_A) == expected
            session.get(Task, expected).status = WorkflowStatus.MERGED
            session.commit()


def test_ready_queue_invalid_sha_rejects_before_querying():
    session = Mock()
    with pytest.raises(BusinessRuleError):
        SqlAlchemyCiStateRepository(session).promote_ready_queued_task("bad")
    session.execute.assert_not_called()
    session.scalar.assert_not_called()
