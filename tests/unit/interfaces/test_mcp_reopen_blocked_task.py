"""Unit and SQLite ORM tests for SH-02B-6 AC-03 & AC-04: ReopenBlockedTaskUseCase and MCP tool."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.fastmcp.exceptions import ToolError
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.task.backlog_dtos import (
    CreateTaskInput,
    ReopenBlockedTaskInput,
    ResumeTaskInput,
    TaskSummary,
)
from agent_workflow.application.task.use_cases.create_task import CreateTaskUseCase
from agent_workflow.application.task.use_cases.reopen_blocked_task import (
    ReopenBlockedTaskUseCase,
)
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.infrastructure.database.models import (
    AgentDispatch,
    Base,
    Task,
    TaskDependency,
    TaskEvent,
)
from agent_workflow.infrastructure.database.repositories.task_backlog_repository import (
    PostgresTaskBacklogRepository,
)
from agent_workflow.interfaces.mcp.server import build_mcp_server

os.environ["WFC_ENABLE_LEGACY_MCP_TOOLS"] = "true"

REPO = "builacviet/agent-workflow"
BASE_SHA = "19acc287ffd3b98f3f8f040870750ddc30ae0ffa"
SUBJECT = "auth0|workflow-test"
DSN = "postgresql+psycopg://user:pass@localhost/test"


@contextmanager
def _sqlite_session():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine, tables=[Task.__table__, TaskDependency.__table__])
    with engine.begin() as conn:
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
        conn.execute(
            text(
                "CREATE TABLE agent_dispatches ("
                "github_app_id INTEGER, "
                "github_installation_id INTEGER, "
                "github_app_slug TEXT, "
                "github_bot_id INTEGER, "
                "dispatch_id TEXT PRIMARY KEY, "
                "role TEXT NOT NULL, "
                "phase TEXT NOT NULL, "
                "subject_type TEXT NOT NULL, "
                "subject_id TEXT NOT NULL, "
                "subject_version TEXT NOT NULL, "
                "task_id TEXT REFERENCES tasks(task_id), "
                "round_number INTEGER, "
                "input_sha TEXT, "
                "status TEXT NOT NULL CHECK (status IN ('ACTIVE','BLOCKED','DONE','ACKNOWLEDGED')), "
                "slot INTEGER UNIQUE CHECK (slot IS NULL OR slot = 1), "
                "deadline REAL NOT NULL, "
                "result_sha TEXT, "
                "detail TEXT NOT NULL DEFAULT '', "
                "error_code TEXT, "
                "CHECK ((status IN ('ACTIVE','BLOCKED') AND slot = 1) OR (status IN ('DONE','ACKNOWLEDGED') AND slot IS NULL))"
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


class _NoLockBacklogRepository(PostgresTaskBacklogRepository):
    def acquire_backlog_lock(self) -> None:
        return None


def _seed_task(
    session: Session,
    *,
    task_id: str,
    status: WorkflowStatus = WorkflowStatus.READY,
    depends_on: tuple[str, ...] = (),
) -> None:
    uow = _SqliteUoW(session)
    repo = _NoLockBacklogRepository(session)
    create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 10.0)
    create_uc.execute(
        CreateTaskInput(
            task_id=task_id,
            title=f"Task {task_id}",
            description="Desc",
            acceptance_criteria=("AC-1",),
            definition_of_done="DoD",
            repository=REPO,
            requested_effort="medium",
            risk_level="low",
            require_verified_effort=True,
            context_paths=("README.md",),
            depends_on=depends_on,
            branch="codex/test",
            base_sha=BASE_SHA,
            authorize=True,
        )
    )
    if status != WorkflowStatus.READY:
        with uow:
            row = session.get(Task, task_id)
            assert row is not None
            row.status = status.value
            uow.commit()


def _seed_dispatch(
    session: Session,
    *,
    dispatch_id: str,
    task_id: str,
    status: str,
    slot: int | None,
) -> None:
    session.add(
        AgentDispatch(
            dispatch_id=dispatch_id,
            role="dev",
            phase="code",
            subject_type="task",
            subject_id=task_id,
            subject_version=f"0:{BASE_SHA}",
            task_id=task_id,
            round_number=0,
            input_sha=BASE_SHA,
            status=status,
            slot=slot,
            deadline=9999.0,
            detail="blocked for recovery test",
        )
    )
    session.commit()


def test_reopen_blocked_task_atomically_releases_slot_transitions_draft_and_logs_event():
    with _sqlite_session() as session:
        _seed_task(session, task_id="DEP-1", status=WorkflowStatus.MERGED)
        _seed_task(
            session,
            task_id="SH-02B-6",
            status=WorkflowStatus.READY,
            depends_on=("DEP-1",),
        )
        _seed_dispatch(
            session,
            dispatch_id="disp-1",
            task_id="SH-02B-6",
            status="BLOCKED",
            slot=1,
        )

        uow = _SqliteUoW(session)
        repo = _NoLockBacklogRepository(session)
        reopen_uc = ReopenBlockedTaskUseCase(uow, repo, clock=lambda: 250.0)

        summary = reopen_uc.execute(
            ReopenBlockedTaskInput(
                task_id="SH-02B-6",
                reason="  Worker timed out; retrying after branch fix  ",
            )
        )

        assert summary.task_id == "SH-02B-6"
        assert summary.status == WorkflowStatus.DRAFT
        assert summary.updated_at == 250.0
        assert summary.dependencies_met is True
        assert summary.depends_on == ("DEP-1",)

        # Dispatch row transitioned to ACKNOWLEDGED with slot = None.
        dispatch_row = session.get(AgentDispatch, "disp-1")
        assert dispatch_row is not None
        assert dispatch_row.status == "ACKNOWLEDGED"
        assert dispatch_row.slot is None

        # Slot 1 is now free for a new ACTIVE dispatch.
        _seed_dispatch(
            session,
            dispatch_id="disp-2",
            task_id="DEP-1",
            status="ACTIVE",
            slot=1,
        )

        # TaskEvent recorded with sanitized reason payload.
        events = list(
            session.scalars(
                select(TaskEvent)
                .where(TaskEvent.task_id == "SH-02B-6")
                .order_by(TaskEvent.event_id.asc())
            )
        )
        reopen_event = events[-1]
        assert reopen_event.action == "TASK_REOPENED_FROM_BLOCKED"
        assert reopen_event.previous_status == WorkflowStatus.READY.value
        assert reopen_event.next_status == WorkflowStatus.DRAFT.value
        assert reopen_event.timestamp == 250.0
        assert json.loads(reopen_event.metadata_text) == {
            "reason": "Worker timed out; retrying after branch fix"
        }


def test_reopen_blocked_task_rejects_invalid_inputs_and_states():
    with _sqlite_session() as session:
        uow = _SqliteUoW(session)
        repo = _NoLockBacklogRepository(session)
        reopen_uc = ReopenBlockedTaskUseCase(uow, repo, clock=lambda: 100.0)

        # Wrong input type.
        with pytest.raises(InvalidApplicationRequestError):
            reopen_uc.execute("not-an-input")  # type: ignore[arg-type]

        # Blank task_id / reason / >500 chars / control chars.
        with pytest.raises(BusinessRuleError, match="task_id"):
            reopen_uc.execute(ReopenBlockedTaskInput(task_id="   ", reason="ok"))
        with pytest.raises(BusinessRuleError, match="reason"):
            reopen_uc.execute(ReopenBlockedTaskInput(task_id="T-1", reason="   "))
        with pytest.raises(BusinessRuleError, match="500"):
            reopen_uc.execute(ReopenBlockedTaskInput(task_id="T-1", reason="x" * 501))
        with pytest.raises(BusinessRuleError, match="control"):
            reopen_uc.execute(
                ReopenBlockedTaskInput(task_id="T-1", reason="bad\x07msg")
            )

        # Unknown task.
        with pytest.raises(BusinessRuleError, match="unknown task"):
            reopen_uc.execute(
                ReopenBlockedTaskInput(task_id="NO-SUCH-TASK", reason="retry")
            )

        # Already APPROVED or ESCALATED.
        for terminal in (
            WorkflowStatus.APPROVED,
            WorkflowStatus.ESCALATED,
            WorkflowStatus.MERGED,
            WorkflowStatus.CANCELLED,
        ):
            tid = f"TERM-{terminal.value}"
            _seed_task(session, task_id=tid, status=terminal)
            with pytest.raises(BusinessRuleError, match=terminal.value):
                reopen_uc.execute(ReopenBlockedTaskInput(task_id=tid, reason="retry"))

        # Task with NO BLOCKED dispatch (only DONE).
        _seed_task(session, task_id="NO-BLOCKED", status=WorkflowStatus.READY)
        _seed_dispatch(
            session,
            dispatch_id="disp-done",
            task_id="NO-BLOCKED",
            status="DONE",
            slot=None,
        )
        with pytest.raises(BusinessRuleError, match="no BLOCKED dispatch"):
            reopen_uc.execute(
                ReopenBlockedTaskInput(task_id="NO-BLOCKED", reason="retry")
            )

        # Task with ACTIVE dispatch.
        _seed_task(session, task_id="HAS-ACTIVE", status=WorkflowStatus.READY)
        _seed_dispatch(
            session,
            dispatch_id="disp-active",
            task_id="HAS-ACTIVE",
            status="ACTIVE",
            slot=1,
        )
        with pytest.raises(BusinessRuleError, match="ACTIVE"):
            reopen_uc.execute(
                ReopenBlockedTaskInput(task_id="HAS-ACTIVE", reason="retry")
            )


def test_mcp_reopen_blocked_task_requires_auth_and_works_in_auth0_and_bearer(
    monkeypatch,
):
    mcp = build_mcp_server()
    tool_names = {tool.name for tool in asyncio.run(mcp.list_tools())}
    assert "reopen_blocked_task" in tool_names

    # Unauthenticated fails closed.
    monkeypatch.setenv("WFC_AUTH_MODE", "bearer")
    monkeypatch.delenv("WFC_AUTH_TOKEN", raising=False)
    with pytest.raises(ToolError, match="workflow access disabled"):
        asyncio.run(
            mcp.call_tool(
                "reopen_blocked_task",
                {"task_id": "SH-02B-6", "reason": "manual recovery"},
            )
        )

    summary = TaskSummary(
        task_id="SH-02B-6",
        title="Unified Watch",
        status=WorkflowStatus.DRAFT,
        repository=REPO,
        branch="codex/sh-02b-6-watch-loop",
        base_sha=BASE_SHA,
        requested_effort="medium",
        risk_level="high",
        priority=100,
        parent_task_id=None,
        depends_on=(),
        dependencies_met=True,
        allowed_write_paths=(),
        created_at=10.0,
        updated_at=20.0,
    )
    reopen_uc = Mock()
    reopen_uc.execute.return_value = summary

    from agent_workflow.composition import postgres_mcp

    monkeypatch.setattr(
        postgres_mcp,
        "postgres_mcp_task_reopen",
        lambda _cfg: nullcontext(reopen_uc),
    )

    # Auth0 mode succeeds.
    monkeypatch.setenv("WFC_AUTH_MODE", "auth0")
    monkeypatch.setenv("WFC_AUTH0_ALLOWED_SUB", SUBJECT)
    monkeypatch.setenv("WFC_AUTH0_SCOPE", "wfc:workflow")
    monkeypatch.setenv("PG_RUNTIME_DSN", DSN)

    token = AccessToken(
        token="synthetic",
        client_id="test",
        scopes=["wfc:workflow"],
        subject=SUBJECT,
    )
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        raw = asyncio.run(
            mcp.call_tool(
                "reopen_blocked_task",
                {"task_id": "SH-02B-6", "reason": "recover blocked slot"},
            )
        )
        blocks = raw[0] if isinstance(raw, tuple) else raw
        payload = json.loads(blocks[0].text)
        assert payload["task_id"] == "SH-02B-6"
        assert payload["status"] == "DRAFT"
        reopen_uc.execute.assert_called_once_with(
            ReopenBlockedTaskInput(task_id="SH-02B-6", reason="recover blocked slot")
        )
    finally:
        auth_context_var.reset(reset)

    # Bearer mode succeeds.
    monkeypatch.setenv("WFC_AUTH_MODE", "bearer")
    monkeypatch.setenv("WFC_AUTH_TOKEN", "x" * 32)
    monkeypatch.setenv("WFC_REVIEWER_ID", "tl-local")
    monkeypatch.setenv("PG_RUNTIME_DSN", DSN)
    monkeypatch.setenv("WFC_REVIEWER_ID", "tl-local")
    tool = mcp._tool_manager.get_tool("reopen_blocked_task")
    fake_ctx = SimpleNamespace(
        request_context=SimpleNamespace(
            request=SimpleNamespace(headers={"authorization": "Bearer " + "x" * 32})
        )
    )
    result = tool.fn(task_id="SH-02B-6", reason="bearer recovery", ctx=fake_ctx)
    assert result["task_id"] == "SH-02B-6"
    assert result["status"] == "DRAFT"


def test_mcp_resume_task_routes_authenticated_request(monkeypatch):
    from agent_workflow.interfaces.mcp import tools as mcp_tools

    monkeypatch.setenv("WFC_AUTH_MODE", "bearer")
    monkeypatch.setenv("WFC_AUTH_TOKEN", "x" * 32)
    monkeypatch.setenv("WFC_REVIEWER_ID", "tl-local")
    monkeypatch.setenv("PG_RUNTIME_DSN", DSN)
    monkeypatch.setattr(mcp_tools, "authorize_techlead", lambda: None)
    summary = TaskSummary(
        task_id="T-RESUME",
        title="Task",
        status=WorkflowStatus.DRAFT,
        repository=REPO,
        branch="feature/resume",
        base_sha=BASE_SHA,
        requested_effort="medium",
        risk_level="low",
        priority=1,
        parent_task_id=None,
        depends_on=(),
        dependencies_met=True,
        allowed_write_paths=("src",),
        created_at=1.0,
        updated_at=2.0,
    )
    use_case = Mock()
    use_case.execute.return_value = summary
    from agent_workflow.composition import postgres_mcp

    monkeypatch.setattr(
        postgres_mcp, "postgres_mcp_task_resume", lambda _cfg: nullcontext(use_case)
    )
    mcp = build_mcp_server()
    tool = mcp._tool_manager.get_tool("resume_task")
    fake_ctx = SimpleNamespace(
        request_context=SimpleNamespace(
            request=SimpleNamespace(headers={"authorization": "Bearer " + "x" * 32})
        )
    )
    result = tool.fn(
        task_id="T-RESUME", resume_mode="resume_code", reason="fix issue", ctx=fake_ctx
    )
    assert result["status"] == "DRAFT"
    use_case.execute.assert_called_once_with(
        ResumeTaskInput("T-RESUME", "resume_code", "fix issue")
    )
