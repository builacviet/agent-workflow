"""PostgreSQL integration coverage for ready queue main-HEAD promotion."""

import json

import pytest
from sqlalchemy import delete, select, update

import tests.integration.postgres.test_pg_ci_state as pg_ci_state
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.infrastructure.database.models import (
    AgentDispatch,
    CITask,
    Task,
    TaskDependency,
    TaskEvent,
)
from agent_workflow.infrastructure.database.repositories.ci_state_repository import (
    SqlAlchemyCiStateRepository,
)

setup = pg_ci_state.setup

SHA = "a" * 40


def _seed(factory, parent):
    ids = [f"{parent}-{suffix}" for suffix in ("A1", "A2", "A3", "B")]
    with factory.get_scoped_session() as session, session.begin():
        session.execute(
            update(Task).where(Task.task_id == parent).values(status="MERGED")
        )
        for index, task_id in enumerate(ids):
            session.add(
                Task(
                    task_id=task_id,
                    metadata_text="{}",
                    repository="builacviet/agent-workflow",
                    branch=f"codex/{task_id}",
                    base_sha=None,
                    requested_effort="medium",
                    require_verified_effort=1,
                    status="QUEUED",
                    priority=0 if index == 3 else index + 1,
                    parent_task_id=parent if index in (0, 2) else None,
                    created_at=1.0,
                    updated_at=1.0,
                )
            )
        session.flush()
        session.add(TaskDependency(task_id=ids[1], depends_on_task_id=parent))
    return ids


def _cleanup(factory, ids):
    with factory.transaction() as conn:
        conn.execute(delete(AgentDispatch).where(AgentDispatch.task_id.in_(ids)))
        conn.execute(delete(CITask).where(CITask.task_id.in_(ids)))
        conn.execute(delete(TaskDependency).where(TaskDependency.task_id.in_(ids)))
        conn.execute(delete(TaskEvent).where(TaskEvent.task_id.in_(ids)))
        conn.execute(delete(Task).where(Task.task_id.in_(ids)))


def test_pg_ready_queue_child_group_before_higher_priority_independent(setup):
    _, factory, parent, _ = setup
    ids = _seed(factory, parent)
    try:
        for expected in ids:
            with factory.get_scoped_session() as session, session.begin():
                repo = SqlAlchemyCiStateRepository(session)
                assert repo.has_ready_queued_task()
                assert repo.promote_ready_queued_task(SHA) == expected
            with factory.get_scoped_session() as session, session.begin():
                repo = SqlAlchemyCiStateRepository(session)
                assert not repo.has_ready_queued_task()
                assert repo.promote_ready_queued_task(SHA) is None
                task = session.get(Task, expected)
                assert task.status == WorkflowStatus.READY
                assert task.base_sha == SHA
                event = session.scalar(
                    select(TaskEvent).where(TaskEvent.task_id == expected)
                )
                assert event.action == "TASK_PROMOTED_FROM_QUEUED"
                assert event.sha == SHA
                assert json.loads(event.metadata_text) == {
                    "source": "watch_main_head",
                    "branch": "main",
                }
                task.status = WorkflowStatus.MERGED
    finally:
        _cleanup(factory, ids)


@pytest.mark.parametrize(
    "blocker",
    [
        "READY",
        "READY_IN_REVIEW",
        "IN_REVIEW",
        "CHANGES_REQUESTED",
        "APPROVED",
        "dispatch",
    ],
)
def test_pg_ready_queue_slot_blockers(setup, blocker):
    _, factory, parent, _ = setup
    ids = _seed(factory, parent)
    try:
        with factory.get_scoped_session() as session, session.begin():
            if blocker == "dispatch":
                session.add(
                    AgentDispatch(
                        dispatch_id=f"{parent}-run",
                        task_id=ids[0],
                        role="reviewer",
                        phase="review",
                        subject_type="task",
                        subject_id=ids[0],
                        subject_version="1",
                        status="ACTIVE",
                        slot=1,
                        deadline=9999999999.0,
                    )
                )
            else:
                session.get(Task, ids[0]).base_sha = SHA
                session.get(Task, ids[0]).status = blocker
                if blocker == "APPROVED":
                    session.add(
                        CITask(
                            task_id=ids[0],
                            pr_number=999,
                            head_sha=SHA,
                            verdict="SUCCESS",
                        )
                    )
        with factory.get_scoped_session() as session, session.begin():
            repo = SqlAlchemyCiStateRepository(session)
            assert not repo.has_ready_queued_task()
            assert repo.promote_ready_queued_task(SHA) is None
            assert session.get(Task, ids[1]).base_sha is None
    finally:
        _cleanup(factory, ids)


def test_pg_ready_queue_skips_locked_candidate(setup):
    _, factory, parent, _ = setup
    ids = _seed(factory, parent)
    try:
        with factory.get_scoped_session() as locked, locked.begin():
            locked.get(Task, ids[0], with_for_update=True)
            with factory.get_scoped_session() as session, session.begin():
                assert (
                    SqlAlchemyCiStateRepository(session).promote_ready_queued_task(SHA)
                    == ids[1]
                )
    finally:
        _cleanup(factory, ids)


@pytest.mark.parametrize("via_update", [False, True])
@pytest.mark.parametrize("with_dependency", [False, True])
def test_pg_authorize_missing_base_sha_queues_ready_tasks(
    setup, via_update, with_dependency
):
    from agent_workflow.application.task.backlog_dtos import (
        CreateTaskInput,
        UpdateTaskInput,
    )
    from agent_workflow.application.task.use_cases.create_task import CreateTaskUseCase
    from agent_workflow.application.task.use_cases.update_task import UpdateTaskUseCase
    from agent_workflow.infrastructure.database.repositories.task_backlog_repository import (
        PostgresTaskBacklogRepository,
    )
    from agent_workflow.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork

    _, factory, parent, _ = setup
    task_id = f"{parent}-C"
    try:
        with factory.get_scoped_session() as session, session.begin():
            session.get(Task, parent).status = WorkflowStatus.MERGED
        with factory.get_scoped_session() as session:
            uow = SqlAlchemyUnitOfWork(session)
            repo = PostgresTaskBacklogRepository(session)
            result = CreateTaskUseCase(uow, repo).execute(
                CreateTaskInput(
                    task_id=task_id,
                    title="Queued",
                    description="Ready queue",
                    acceptance_criteria=("AC",),
                    definition_of_done="Done",
                    repository="builacviet/agent-workflow",
                    requested_effort="medium",
                    risk_level="medium",
                    require_verified_effort=True,
                    context_paths=("src/agent_workflow/domain/states.py",),
                    branch="codex/queued",
                    depends_on=(parent,) if with_dependency else (),
                    authorize=not via_update,
                )
            )
            if via_update:
                result = UpdateTaskUseCase(uow, repo).execute(
                    UpdateTaskInput(task_id=task_id, authorize=True)
                )
            assert result.status == WorkflowStatus.READY
            assert result.base_sha is None
            assert result.dependencies_met
        with factory.get_scoped_session() as session:
            actions = list(
                session.scalars(
                    select(TaskEvent.action)
                    .where(TaskEvent.task_id == task_id)
                    .order_by(TaskEvent.event_id)
                )
            )
            assert actions[-1] == "TASK_AUTHORIZED"
    finally:
        _cleanup(factory, [task_id])
