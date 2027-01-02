"""MCP dispatch, ORM persistence/reader, and DRAFT isolation tests for SH-01."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.fastmcp.exceptions import ToolError
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from agent_workflow.application.exceptions import CorruptedPersistenceDataError
from agent_workflow.application.review.dtos import PreviousReview, ReviewFinding
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextInput,
    GetReviewContextUseCase,
)
from agent_workflow.application.review.use_cases.get_review_result import (
    GetReviewResultUseCase,
)
from agent_workflow.application.task.backlog_dtos import (
    CreateTaskInput,
    ListTasksInput,
    TaskDetails,
    TaskSummary,
    UpdateTaskInput,
)
from agent_workflow.application.task.use_cases.create_task import CreateTaskUseCase
from agent_workflow.application.task.use_cases.list_tasks import ListTasksUseCase
from agent_workflow.application.task.use_cases.update_task import UpdateTaskUseCase
from agent_workflow.application.techlead.dtos import GitHubPullRequest
from agent_workflow.composition import postgres_mcp
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.infrastructure.database.models import (
    Base,
    Task,
    TaskDependency,
)
from agent_workflow.infrastructure.database.readers.review_queue_reader import (
    PostgresReviewQueueReader,
)
from agent_workflow.infrastructure.database.readers.task_backlog_reader import (
    PostgresTaskBacklogReader,
)
from agent_workflow.infrastructure.database.readers.task_snapshot_reader import (
    TaskSnapshotReader,
    TaskSnapshotReviewReader,
)
from agent_workflow.infrastructure.database.repositories.review_writes import (
    PostgresReviewWrites,
)
from agent_workflow.infrastructure.database.repositories.task_backlog_repository import (
    PostgresTaskBacklogRepository,
)
from agent_workflow.infrastructure.database.repositories.task_handoff import (
    PostgresHandoffRepository,
)
from agent_workflow.infrastructure.database.repositories.task_repository import (
    SqlAlchemyTaskRepository,
)
from agent_workflow.infrastructure.logging.task_log_reader import TaskLogReader
from agent_workflow.interfaces.mcp import server as mcp_server
from agent_workflow.interfaces.mcp.server import build_mcp_server
from agent_workflow.interfaces.mcp.tools import _validate_phase_assignment_agent_ids

os.environ["WFC_ENABLE_LEGACY_MCP_TOOLS"] = "true"

REPO = "builacviet/agent-workflow"
BASE_SHA = "19acc287ffd3b98f3f8f040870750ddc30ae0ffa"
SUBJECT = "auth0|workflow-test"
DSN = "postgresql+psycopg://user:pass@localhost/test"


@pytest.fixture(autouse=True)
def _isolated_sandbox_state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WFC_SANDBOX_STATE_DIR", str(tmp_path / "sandbox-state"))


def test_mcp_phase_assignment_unknown_agent_fails_before_use_case_call():
    reader = SimpleNamespace(
        list_agents=lambda: (SimpleNamespace(agent_id="codex-coder"),)
    )
    use_case = SimpleNamespace(_agent_config_reader=reader)
    assignments = {"dev.code": SimpleNamespace(agent="missing-agent")}

    with pytest.raises(BusinessRuleError, match="valid agents: codex-coder"):
        _validate_phase_assignment_agent_ids(use_case, assignments)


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
    """SQLite lacks pg_advisory_xact_lock; exercise all ORM SQL on SQLite."""

    def acquire_backlog_lock(self) -> None:
        return None


def test_orm_backlog_lifecycle_ordering_filters_and_dependencies_met():
    with _sqlite_session() as session:
        uow = _SqliteUoW(session)
        repo = _NoLockBacklogRepository(session)
        reader = PostgresTaskBacklogReader(session)
        clock_values = iter([10.0, 20.0, 30.0, 40.0, 50.0])
        clock = lambda: next(clock_values)  # noqa: E731

        create_uc = CreateTaskUseCase(uow, repo, clock=clock)
        update_uc = UpdateTaskUseCase(uow, repo, clock=clock)
        list_uc = ListTasksUseCase(reader)

        # Parent task (priority 50, created at 10.0)
        parent = create_uc.execute(
            CreateTaskInput(
                task_id="PARENT-1",
                title="Parent task",
                description="Parent desc",
                acceptance_criteria=("AC-1",),
                definition_of_done="DoD",
                repository=REPO,
                requested_effort="medium",
                risk_level="low",
                require_verified_effort=True,
                context_paths=("README.md",),
                priority=50,
                branch="codex/parent-1",
                base_sha=BASE_SHA,
                authorize=True,
            )
        )
        assert parent.status == WorkflowStatus.READY

        # Child 1 (priority 10, depends on PARENT-1)
        child1 = create_uc.execute(
            CreateTaskInput(
                task_id="CHILD-1",
                title="High prio child",
                description="Child 1 desc",
                acceptance_criteria=("AC-1",),
                definition_of_done="DoD",
                repository=REPO,
                requested_effort="medium",
                risk_level="medium",
                require_verified_effort=True,
                context_paths=("src/agent_workflow/domain/states.py",),
                allowed_write_paths=("src/agent_workflow/domain/states.py",),
                parent_task_id="PARENT-1",
                depends_on=("PARENT-1",),
                priority=10,
            )
        )
        assert child1.status == WorkflowStatus.DRAFT
        assert child1.dependencies_met is False

        # Child 2 (priority 50, created after PARENT-1)
        create_uc.execute(
            CreateTaskInput(
                task_id="CHILD-2",
                title="Later child",
                description="Child 2 desc",
                acceptance_criteria=("AC-1",),
                definition_of_done="DoD",
                repository=REPO,
                requested_effort="instant",
                risk_level="low",
                require_verified_effort=False,
                context_paths=("README.md",),
                parent_task_id="PARENT-1",
                priority=50,
            )
        )

        # Ordered by priority ASC, created_at ASC
        all_tasks = list_uc.execute(ListTasksInput())
        assert [t.task_id for t in all_tasks] == ["CHILD-1", "PARENT-1", "CHILD-2"]

        # Filter by status
        drafts = list_uc.execute(ListTasksInput(status="DRAFT"))
        assert [t.task_id for t in drafts] == ["CHILD-1", "CHILD-2"]

        # Filter by parent_task_id
        children = list_uc.execute(ListTasksInput(parent_task_id="PARENT-1"))
        assert [t.task_id for t in children] == ["CHILD-1", "CHILD-2"]
        assert children[0].dependencies_met is False

        for state in (WorkflowStatus.APPROVED, WorkflowStatus.CANCELLED):
            with uow:
                parent_row = session.get(Task, "PARENT-1")
                parent_row.status = state.value
                uow.commit()
            assert not list_uc.execute(ListTasksInput(parent_task_id="PARENT-1"))[
                0
            ].dependencies_met

        # Merge PARENT-1 -> CHILD-1 dependencies_met becomes True
        with uow:
            parent_row = session.get(Task, "PARENT-1")
            assert parent_row is not None
            parent_row.status = WorkflowStatus.MERGED.value
            uow.commit()

        children_after = list_uc.execute(ListTasksInput(parent_task_id="PARENT-1"))
        assert children_after[0].dependencies_met is True
        assert children_after[0].depends_on == ("PARENT-1",)
        assert children_after[0].allowed_write_paths == (
            "src/agent_workflow/domain/states.py",
        )

        # Update CHILD-1 and authorize it
        promoted = update_uc.execute(
            UpdateTaskInput(
                task_id="CHILD-1",
                branch="codex/child-1",
                base_sha=BASE_SHA,
                authorize=True,
            )
        )
        assert promoted.status == WorkflowStatus.READY
        assert promoted.dependencies_met is True


def test_draft_tasks_are_isolated_from_review_and_handoff_flows():
    with _sqlite_session() as session:
        uow = _SqliteUoW(session)
        repo = _NoLockBacklogRepository(session)
        create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 10.0)
        create_uc.execute(
            CreateTaskInput(
                task_id="DRAFT-ONLY",
                title="Draft task",
                description="Not ready",
                acceptance_criteria=(),
                definition_of_done="",
                repository=REPO,
                requested_effort="medium",
                risk_level="low",
                require_verified_effort=True,
                context_paths=(),
            )
        )

        assert PostgresReviewQueueReader(session).read(None) == ()
        assert SqlAlchemyTaskRepository(session).get_task("DRAFT-ONLY") is None
        assert PostgresHandoffRepository(session).lock_task("DRAFT-ONLY") is None
        assert PostgresReviewWrites(session).lock_task("DRAFT-ONLY") is None


def test_mcp_backlog_tools_require_auth_and_dispatch_in_auth0_and_bearer(monkeypatch):
    mcp = build_mcp_server()
    tool_names = {tool.name for tool in asyncio.run(mcp.list_tools())}
    assert {"create_task", "update_task", "list_tasks"} <= tool_names

    # Unauthenticated call fails closed.
    monkeypatch.setenv("WFC_AUTH_MODE", "bearer")
    monkeypatch.delenv("WFC_AUTH_TOKEN", raising=False)
    with pytest.raises(ToolError, match="workflow access disabled"):
        asyncio.run(mcp.call_tool("list_tasks", {}))

    # Authorized call dispatches to providers and returns wire response.
    monkeypatch.setenv("WFC_AUTH_MODE", "auth0")
    monkeypatch.setenv("WFC_AUTH0_ALLOWED_SUB", SUBJECT)
    monkeypatch.setenv("WFC_AUTH0_SCOPE", "wfc:workflow")
    monkeypatch.setenv("PG_RUNTIME_DSN", DSN)

    summary = TaskSummary(
        task_id="SH-01",
        title="Backlog",
        status=WorkflowStatus.DRAFT,
        repository=REPO,
        branch=None,
        base_sha=None,
        requested_effort="medium",
        risk_level="medium",
        priority=100,
        parent_task_id=None,
        depends_on=(),
        dependencies_met=True,
        allowed_write_paths=("src/agent_workflow/domain/states.py",),
        created_at=10.0,
        updated_at=10.0,
    )
    create_uc = Mock()
    create_uc.execute.return_value = summary
    update_uc = Mock()
    update_uc.execute.return_value = summary
    list_uc = Mock()
    list_uc.execute.return_value = (summary,)

    monkeypatch.setattr(
        postgres_mcp,
        "postgres_mcp_task_backlog_writes",
        lambda _cfg: nullcontext((create_uc, update_uc)),
    )
    monkeypatch.setattr(
        postgres_mcp,
        "postgres_mcp_task_backlog_reads",
        lambda _cfg: nullcontext(list_uc),
    )

    token = AccessToken(
        token="synthetic",
        client_id="test",
        scopes=["wfc:workflow"],
        subject=SUBJECT,
    )
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        suggest_result = asyncio.run(
            mcp.call_tool(
                "suggest_task_paths",
                {"paths": ["src/agent_workflow/domain/states.py"]},
            )
        )
        suggest_blocks = (
            suggest_result[0] if isinstance(suggest_result, tuple) else suggest_result
        )
        suggest_payload = json.loads(suggest_blocks[0].text)
        scope_digest = suggest_payload["scope_digest"]
        assert scope_digest

        created_result = asyncio.run(
            mcp.call_tool(
                "create_task",
                {
                    "task_id": "SH-01",
                    "title": "Backlog",
                    "description": "Desc",
                    "acceptance_criteria": ["AC-1"],
                    "definition_of_done": "DoD",
                    "repository": REPO,
                    "requested_effort": "medium",
                    "risk_level": "medium",
                    "require_verified_effort": True,
                    "context_paths": ["README.md"],
                    "allowed_write_paths": ["src/agent_workflow/domain/states.py"],
                    "scope_digest": scope_digest,
                },
            )
        )
        created_blocks = (
            created_result[0] if isinstance(created_result, tuple) else created_result
        )
        assert json.loads(created_blocks[0].text)["status"] == "DRAFT"

        updated_result = asyncio.run(
            mcp.call_tool("update_task", {"task_id": "SH-01", "priority": 20})
        )
        updated_blocks = (
            updated_result[0] if isinstance(updated_result, tuple) else updated_result
        )
        assert json.loads(updated_blocks[0].text)["task_id"] == "SH-01"

        listed_result = asyncio.run(mcp.call_tool("list_tasks", {"status": "DRAFT"}))
        listed_blocks = (
            listed_result[0] if isinstance(listed_result, tuple) else listed_result
        )
        listed = json.loads(listed_blocks[0].text)
        assert listed["tasks"][0]["task_id"] == "SH-01"
        assert listed["tasks"][0]["dependencies_met"] is True
    finally:
        auth_context_var.reset(reset)

    # Also verify bearer mode auth succeeds when token + reviewer are configured.
    monkeypatch.setenv("WFC_AUTH_MODE", "bearer")
    monkeypatch.setenv("WFC_AUTH_TOKEN", "x" * 32)
    monkeypatch.setenv("WFC_REVIEWER_ID", "tl-local")
    list_tool = mcp._tool_manager.get_tool("list_tasks")
    fake_ctx = SimpleNamespace(
        request_context=SimpleNamespace(
            request=SimpleNamespace(headers={"authorization": "Bearer " + "x" * 32})
        )
    )
    result = list_tool.fn(ctx=fake_ctx, status="DRAFT", parent_task_id=None)
    assert result["tasks"][0]["task_id"] == "SH-01"
    assert result["tasks"][0]["phase_assignments"] == {}


def test_phase_assignments_persist_in_metadata_and_validate_strictly(monkeypatch):
    with _sqlite_session() as session:
        uow = _SqliteUoW(session)
        repo = _NoLockBacklogRepository(session)
        reader = PostgresTaskBacklogReader(session)
        create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 100.0)
        update_uc = UpdateTaskUseCase(uow, repo, clock=lambda: 200.0)
        list_uc = ListTasksUseCase(reader)

        created = create_uc.execute(
            CreateTaskInput(
                task_id="PA-1",
                title="Phase assignment task",
                description="Persist phase assignments in tasks.metadata",
                acceptance_criteria=("AC-04",),
                definition_of_done="DoD",
                repository=REPO,
                requested_effort="medium",
                risk_level="low",
                require_verified_effort=True,
                context_paths=("README.md",),
                phase_assignments={
                    "dev.code": {
                        "agent": "codex-coder",
                        "provider": "openai",
                        "model": "gpt-5.4",
                        "effort": "high",
                    },
                    "tl.review": {"agent": "claude-reviewer"},
                },
            )
        )
        assert created.phase_assignments["dev.code"].agent == "codex-coder"
        assert created.phase_assignments["dev.code"].model == "gpt-5.4"
        assert created.phase_assignments["tl.review"].provider is None

        # Verify persisted JSON inside tasks.metadata alongside allowed_write_paths.
        row = session.get(Task, "PA-1")
        assert row is not None
        stored = json.loads(row.metadata_text)
        assert stored["phase_assignments"]["dev.code"]["agent"] == "codex-coder"
        assert "allowed_write_paths" in stored

        # Omitting phase_assignments on update preserves existing assignments.
        kept = update_uc.execute(UpdateTaskInput(task_id="PA-1", priority=42))
        assert set(kept.phase_assignments) == {"dev.code", "tl.review"}

        # Providing new phase_assignments replaces them; list_tasks returns them.
        replaced = update_uc.execute(
            UpdateTaskInput(
                task_id="PA-1",
                phase_assignments={"dev.code": {"agent": "antigravity-coder"}},
            )
        )
        assert list(replaced.phase_assignments) == ["dev.code"]
        assert replaced.phase_assignments["dev.code"].agent == "antigravity-coder"

        listed = list_uc.execute(ListTasksInput())
        assert len(listed) == 1
        assert listed[0].phase_assignments["dev.code"].agent == "antigravity-coder"

        # Legacy row without phase_assignments in metadata defaults cleanly to {}.
        with uow:
            legacy_row = session.get(Task, "PA-1")
            assert legacy_row is not None
            legacy_meta = json.loads(legacy_row.metadata_text)
            del legacy_meta["phase_assignments"]
            legacy_row.metadata_text = json.dumps(legacy_meta)
            uow.commit()
        legacy_listed = list_uc.execute(ListTasksInput())
        assert legacy_listed[0].phase_assignments == {}

        # MCP tool validation: valid call + invalid key / extra field / >16 entries rejected.
        mcp = build_mcp_server()
        monkeypatch.setenv("WFC_AUTH_MODE", "auth0")
        monkeypatch.setenv("WFC_AUTH0_ALLOWED_SUB", SUBJECT)
        monkeypatch.setenv("WFC_AUTH0_SCOPE", "wfc:workflow")
        monkeypatch.setenv("PG_RUNTIME_DSN", DSN)

        monkeypatch.setattr(
            postgres_mcp,
            "postgres_mcp_task_backlog_writes",
            lambda _cfg: nullcontext((create_uc, update_uc)),
        )
        monkeypatch.setattr(
            postgres_mcp,
            "postgres_mcp_task_backlog_reads",
            lambda _cfg: nullcontext(list_uc),
        )
        token = AccessToken(
            token="synthetic",
            client_id="test",
            scopes=["wfc:workflow"],
            subject=SUBJECT,
        )
        reset = auth_context_var.set(AuthenticatedUser(token))
        try:
            ok = asyncio.run(
                mcp.call_tool(
                    "create_task",
                    {
                        "task_id": "PA-MCP-1",
                        "title": "MCP PA",
                        "description": "Desc",
                        "acceptance_criteria": ["AC-04"],
                        "definition_of_done": "DoD",
                        "repository": REPO,
                        "requested_effort": "medium",
                        "risk_level": "low",
                        "require_verified_effort": True,
                        "context_paths": ["README.md"],
                        "phase_assignments": {
                            "dev.code": {
                                "agent": "codex-coder",
                                "model": "gpt-5.4",
                            }
                        },
                    },
                )
            )
            ok_blocks = ok[0] if isinstance(ok, tuple) else ok
            payload = json.loads(ok_blocks[0].text)
            assert payload["phase_assignments"]["dev.code"]["agent"] == "codex-coder"
            assert payload["phase_assignments"]["dev.code"]["model"] == "gpt-5.4"

            # Extra field rejected (extra="forbid").
            with pytest.raises(ToolError):
                asyncio.run(
                    mcp.call_tool(
                        "update_task",
                        {
                            "task_id": "PA-MCP-1",
                            "phase_assignments": {
                                "dev.code": {
                                    "agent": "codex-coder",
                                    "unknown": "nope",
                                }
                            },
                        },
                    )
                )

            # Invalid key (missing dot) rejected.
            with pytest.raises(ToolError):
                asyncio.run(
                    mcp.call_tool(
                        "update_task",
                        {
                            "task_id": "PA-MCP-1",
                            "phase_assignments": {"devcode": {"agent": "codex-coder"}},
                        },
                    )
                )

            # >16 entries rejected.
            too_many = {f"role{i}.phase": {"agent": "codex-coder"} for i in range(17)}
            with pytest.raises(ToolError):
                asyncio.run(
                    mcp.call_tool(
                        "update_task",
                        {
                            "task_id": "PA-MCP-1",
                            "phase_assignments": too_many,
                        },
                    )
                )
        finally:
            auth_context_var.reset(reset)


def test_mcp_suggest_task_paths_and_scope_digest_gate(tmp_path, monkeypatch):
    (tmp_path / "src/pkg").mkdir(parents=True)
    (tmp_path / "tests/unit").mkdir(parents=True)
    (tmp_path / "tests/e2e").mkdir(parents=True)
    (tmp_path / "tests/policy").mkdir(parents=True)
    (tmp_path / "src/pkg/core.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "src/pkg/consumer.py").write_text(
        "from pkg.core import VALUE\n", encoding="utf-8"
    )
    (tmp_path / "tests/unit/test_core.py").write_text(
        "from pkg.core import VALUE\n", encoding="utf-8"
    )
    (tmp_path / "tests/e2e/test_core_e2e.py").write_text(
        "from pkg.core import VALUE\n", encoding="utf-8"
    )
    (tmp_path / "tests/policy/test_core_policy.py").write_text(
        "from pkg.core import VALUE\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    with _sqlite_session() as session:
        uow = _SqliteUoW(session)
        repo = _NoLockBacklogRepository(session)
        reader = PostgresTaskBacklogReader(session)
        create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 100.0)
        update_uc = UpdateTaskUseCase(uow, repo, clock=lambda: 200.0)
        list_uc = ListTasksUseCase(reader)

        mcp = build_mcp_server()
        monkeypatch.setenv("WFC_AUTH_MODE", "auth0")
        monkeypatch.setenv("WFC_AUTH0_ALLOWED_SUB", SUBJECT)
        monkeypatch.setenv("WFC_AUTH0_SCOPE", "wfc:workflow")
        monkeypatch.setenv("PG_RUNTIME_DSN", DSN)

        monkeypatch.setattr(
            postgres_mcp,
            "postgres_mcp_task_backlog_writes",
            lambda _cfg: nullcontext((create_uc, update_uc)),
        )
        monkeypatch.setattr(
            postgres_mcp,
            "postgres_mcp_task_backlog_reads",
            lambda _cfg: nullcontext(list_uc),
        )
        token = AccessToken(
            token="synthetic",
            client_id="test",
            scopes=["wfc:workflow"],
            subject=SUBJECT,
        )
        reset = auth_context_var.set(AuthenticatedUser(token))
        try:
            suggest_raw = asyncio.run(
                mcp.call_tool("suggest_task_paths", {"paths": ["src/pkg/core.py"]})
            )
            suggest_blocks = (
                suggest_raw[0] if isinstance(suggest_raw, tuple) else suggest_raw
            )
            suggested = json.loads(suggest_blocks[0].text)
            assert suggested["primary"] == ["src/pkg/core.py"]
            assert suggested["recommended_write_paths"] == ["tests/unit/test_core.py"]
            assert suggested["recommended_context_paths"] == ["src/pkg/consumer.py"]
            assert (
                "tests/policy/test_core_policy.py"
                in suggested["protected_paths_touched"]
            )
            assert len(suggested["scope_digest"]) == 16

            # Missing or mismatched scope_digest is rejected on create_task.
            with pytest.raises(ToolError, match="suggest_task_paths"):
                asyncio.run(
                    mcp.call_tool(
                        "create_task",
                        {
                            "task_id": "GATE-1",
                            "title": "Gate",
                            "description": "Desc",
                            "acceptance_criteria": ["AC-1"],
                            "definition_of_done": "DoD",
                            "repository": REPO,
                            "requested_effort": "medium",
                            "risk_level": "low",
                            "require_verified_effort": True,
                            "context_paths": ["src/pkg/consumer.py"],
                            "allowed_write_paths": ["src/pkg/core.py"],
                        },
                    )
                )

            with pytest.raises(ToolError, match="suggest_task_paths"):
                asyncio.run(
                    mcp.call_tool(
                        "create_task",
                        {
                            "task_id": "GATE-1",
                            "title": "Gate",
                            "description": "Desc",
                            "acceptance_criteria": ["AC-1"],
                            "definition_of_done": "DoD",
                            "repository": REPO,
                            "requested_effort": "medium",
                            "risk_level": "low",
                            "require_verified_effort": True,
                            "context_paths": ["src/pkg/consumer.py"],
                            "allowed_write_paths": ["src/pkg/core.py"],
                            "scope_digest": "deadbeef00000000",
                        },
                    )
                )

            # Valid scope_digest allows create_task.
            created_raw = asyncio.run(
                mcp.call_tool(
                    "create_task",
                    {
                        "task_id": "GATE-1",
                        "title": "Gate",
                        "description": "Desc",
                        "acceptance_criteria": ["AC-1"],
                        "definition_of_done": "DoD",
                        "repository": REPO,
                        "requested_effort": "medium",
                        "risk_level": "low",
                        "require_verified_effort": True,
                        "context_paths": ["src/pkg/consumer.py"],
                        "allowed_write_paths": ["src/pkg/core.py"],
                        "scope_digest": suggested["scope_digest"],
                    },
                )
            )
            created_blocks = (
                created_raw[0] if isinstance(created_raw, tuple) else created_raw
            )
            assert json.loads(created_blocks[0].text)["task_id"] == "GATE-1"

            # update_task with authorize=True requires valid scope_digest.
            with pytest.raises(ToolError, match="suggest_task_paths"):
                asyncio.run(
                    mcp.call_tool(
                        "update_task",
                        {
                            "task_id": "GATE-1",
                            "branch": "codex/gate-1",
                            "authorize": True,
                        },
                    )
                )

            auth_raw = asyncio.run(
                mcp.call_tool(
                    "update_task",
                    {
                        "task_id": "GATE-1",
                        "branch": "codex/gate-1",
                        "authorize": True,
                        "scope_digest": suggested["scope_digest"],
                    },
                )
            )
            auth_blocks = auth_raw[0] if isinstance(auth_raw, tuple) else auth_raw
            assert json.loads(auth_blocks[0].text)["status"] == "READY"
        finally:
            auth_context_var.reset(reset)


def test_list_tasks_terminal_filtering_and_limit():
    with _sqlite_session() as session:
        uow = _SqliteUoW(session)
        repo = _NoLockBacklogRepository(session)
        reader = PostgresTaskBacklogReader(session)
        clock_values = iter([10.0, 20.0, 30.0, 40.0])
        create_uc = CreateTaskUseCase(uow, repo, clock=lambda: next(clock_values))
        list_uc = ListTasksUseCase(reader)

        for idx, tid in enumerate(
            ("T-ACTIVE-1", "T-MERGED", "T-CANCELLED", "T-ACTIVE-2")
        ):
            create_uc.execute(
                CreateTaskInput(
                    task_id=tid,
                    title=f"Task {tid}",
                    description="Desc",
                    acceptance_criteria=("AC-1",),
                    definition_of_done="DoD",
                    repository=REPO,
                    requested_effort="medium",
                    risk_level="low",
                    require_verified_effort=True,
                    context_paths=("README.md",),
                    branch=f"task/{tid.lower()}",
                    base_sha=BASE_SHA,
                    priority=10 + idx,
                )
            )

        with uow:
            session.get(Task, "T-MERGED").status = WorkflowStatus.MERGED.value
            session.get(Task, "T-CANCELLED").status = WorkflowStatus.CANCELLED.value
            uow.commit()

        default_ids = [t.task_id for t in list_uc.execute(ListTasksInput())]
        assert default_ids == ["T-ACTIVE-1", "T-ACTIVE-2"]

        all_ids = [
            t.task_id for t in list_uc.execute(ListTasksInput(include_terminal=True))
        ]
        assert all_ids == ["T-ACTIVE-1", "T-MERGED", "T-CANCELLED", "T-ACTIVE-2"]

        merged_ids = [
            t.task_id for t in list_uc.execute(ListTasksInput(status="MERGED"))
        ]
        assert merged_ids == ["T-MERGED"]

        cancelled_ids = [
            t.task_id for t in list_uc.execute(ListTasksInput(status="CANCELLED"))
        ]
        assert cancelled_ids == ["T-CANCELLED"]

        limited_ids = [t.task_id for t in list_uc.execute(ListTasksInput(limit=1))]
        assert limited_ids == ["T-ACTIVE-1"]

        limited_all_ids = [
            t.task_id
            for t in list_uc.execute(ListTasksInput(include_terminal=True, limit=3))
        ]
        assert limited_all_ids == ["T-ACTIVE-1", "T-MERGED", "T-CANCELLED"]

        with pytest.raises(ValueError, match="positive integer"):
            reader.list_tasks(limit=0)


def test_mcp_list_tasks_compact_payload_and_update_task_direct_lookup(monkeypatch):
    with _sqlite_session() as session:
        uow = _SqliteUoW(session)
        repo = _NoLockBacklogRepository(session)
        reader = PostgresTaskBacklogReader(session)
        create_uc = CreateTaskUseCase(uow, repo, clock=lambda: 100.0)
        update_uc = UpdateTaskUseCase(uow, repo, clock=lambda: 200.0)

        create_uc.execute(
            CreateTaskInput(
                task_id="COMPACT-1",
                title="Compact",
                description="Desc",
                acceptance_criteria=("AC-1",),
                definition_of_done="DoD",
                repository=REPO,
                requested_effort="medium",
                risk_level="low",
                require_verified_effort=True,
                context_paths=("README.md",),
                allowed_write_paths=("src/agent_workflow/domain/states.py",),
                branch="task/compact-1",
                base_sha=BASE_SHA,
            )
        )

        class TrackingReader:
            def __init__(self, inner: PostgresTaskBacklogReader) -> None:
                self._inner = inner
                self.list_calls = 0
                self.get_calls = 0

            def list_tasks(self, **kwargs):
                self.list_calls += 1
                return self._inner.list_tasks(**kwargs)

            def get_task(self, task_id: str):
                self.get_calls += 1
                return self._inner.get_task(task_id)

        tracker = TrackingReader(reader)
        list_uc = ListTasksUseCase(tracker)

        mcp = build_mcp_server()
        monkeypatch.setenv("WFC_AUTH_MODE", "auth0")
        monkeypatch.setenv("WFC_AUTH0_ALLOWED_SUB", SUBJECT)
        monkeypatch.setenv("WFC_AUTH0_SCOPE", "wfc:workflow")
        monkeypatch.setenv("PG_RUNTIME_DSN", DSN)

        monkeypatch.setattr(
            postgres_mcp,
            "postgres_mcp_task_backlog_writes",
            lambda _cfg: nullcontext((create_uc, update_uc)),
        )
        monkeypatch.setattr(
            postgres_mcp,
            "postgres_mcp_task_backlog_reads",
            lambda _cfg: nullcontext(list_uc),
        )

        token = AccessToken(
            token="synthetic",
            client_id="test",
            scopes=["wfc:workflow"],
            subject=SUBJECT,
        )
        reset = auth_context_var.set(AuthenticatedUser(token))
        try:
            listed_raw = asyncio.run(
                mcp.call_tool("list_tasks", {"include_terminal": False, "limit": 10})
            )
            listed_blocks = (
                listed_raw[0] if isinstance(listed_raw, tuple) else listed_raw
            )
            listed = json.loads(listed_blocks[0].text)
            assert len(listed["tasks"]) == 1
            item = listed["tasks"][0]
            assert set(item.keys()) == {
                "task_id",
                "title",
                "status",
                "repository",
                "branch",
                "base_sha",
                "requested_effort",
                "risk_level",
                "priority",
                "parent_task_id",
                "depends_on",
                "dependencies_met",
                "phase_assignments",
                "created_at",
                "updated_at",
            }
            for omitted in (
                "allowed_write_paths",
                "suggested_missing_paths",
                "suggested_missing_source_paths",
                "suggested_missing_test_paths",
                "auto_added_test_paths",
                "protected_paths_warning",
            ):
                assert omitted not in item

            with pytest.raises(ToolError, match="positive integer"):
                asyncio.run(mcp.call_tool("list_tasks", {"limit": 0}))

            tracker.list_calls = 0
            tracker.get_calls = 0
            from agent_workflow.application.task.write_path_suggester import (
                compute_scope_digest,
            )

            digest = compute_scope_digest(("src/agent_workflow/domain/states.py",))
            auth_raw = asyncio.run(
                mcp.call_tool(
                    "update_task",
                    {
                        "task_id": "COMPACT-1",
                        "authorize": True,
                        "scope_digest": digest,
                    },
                )
            )
            auth_blocks = auth_raw[0] if isinstance(auth_raw, tuple) else auth_raw
            updated = json.loads(auth_blocks[0].text)
            assert updated["status"] == "READY"
            assert "allowed_write_paths" in updated
            assert tracker.get_calls == 1
            assert tracker.list_calls == 0
        finally:
            auth_context_var.reset(reset)


def test_mcp_create_and_update_task_skip_pre_uow_agent_query(monkeypatch):
    """MCP tools must not query agent_config_reader before entering the rollback_only UoW."""
    from datetime import UTC, datetime

    from agent_workflow.application.task.backlog_dtos import TaskSummary
    from agent_workflow.domain.states import WorkflowStatus

    summary = TaskSummary(
        task_id="UOW-1",
        title="UoW test",
        status=WorkflowStatus.DRAFT,
        repository=REPO,
        branch="task/UOW-1",
        base_sha=None,
        requested_effort="medium",
        risk_level="low",
        priority=100,
        parent_task_id=None,
        depends_on=(),
        dependencies_met=True,
        allowed_write_paths=(),
        suggested_missing_paths=(),
        suggested_missing_source_paths=(),
        suggested_missing_test_paths=(),
        auto_added_test_paths=(),
        protected_paths_warning=(),
        phase_assignments={},
        created_at=datetime.now(UTC).timestamp(),
        updated_at=datetime.now(UTC).timestamp(),
    )

    state = {"reader_queried_before_uow": False}

    class _GuardReader:
        def list_agents(self):
            state["reader_queried_before_uow"] = True
            return (SimpleNamespace(agent_id="agy-dev"),)

    class _GuardUseCase:
        def __init__(self):
            self._agent_config_reader = _GuardReader()

        def execute(self, _request):
            assert state["reader_queried_before_uow"] is False, (
                "agent_config_reader was queried before UnitOfWork began"
            )
            return summary

    mcp = build_mcp_server()
    monkeypatch.setenv("WFC_AUTH_MODE", "auth0")
    monkeypatch.setenv("WFC_AUTH0_ALLOWED_SUB", SUBJECT)
    monkeypatch.setenv("WFC_AUTH0_SCOPE", "wfc:workflow")
    monkeypatch.setenv("PG_RUNTIME_DSN", DSN)
    monkeypatch.setattr(
        postgres_mcp,
        "postgres_mcp_task_backlog_writes",
        lambda _cfg: nullcontext((_GuardUseCase(), _GuardUseCase())),
    )
    token = AccessToken(
        token="synthetic",
        client_id="test",
        scopes=["wfc:workflow"],
        subject=SUBJECT,
    )
    ctx_reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        asyncio.run(
            mcp.call_tool(
                "create_task",
                {
                    "task_id": "UOW-1",
                    "title": "UoW test",
                    "description": "desc",
                    "acceptance_criteria": ["ac1"],
                    "definition_of_done": "dod",
                    "repository": REPO,
                    "branch": "task/UOW-1",
                    "requested_effort": "medium",
                    "risk_level": "low",
                    "require_verified_effort": False,
                    "context_paths": [],
                    "phase_assignments": {"dev.code": {"agent": "agy-dev"}},
                },
            )
        )
        asyncio.run(
            mcp.call_tool(
                "update_task",
                {
                    "task_id": "UOW-1",
                    "phase_assignments": {"dev.code": {"agent": "agy-dev"}},
                },
            )
        )
    finally:
        auth_context_var.reset(ctx_reset)


def _snapshot_session(status, dispatch_status=None):
    row = SimpleNamespace(
        task_id="SNAP-1",
        metadata_text=json.dumps({"title": "Snapshot", "description": "Contract"}),
        repository=REPO,
        branch="task/snapshot",
        base_sha=BASE_SHA,
        current_head_sha=BASE_SHA,
        requested_effort="medium",
        require_verified_effort=False,
        max_review_rounds=2,
        completed_review_rounds=1,
        status=status,
        priority=100,
        parent_task_id=None,
        created_at=1000.0,
        updated_at=1100.0,
    )
    dispatch = SimpleNamespace(
        dispatch_id="d1",
        role="dev",
        phase="code",
        status=dispatch_status
        or ("PRE_PUBLISH_BLOCKED" if status == "BLOCKED" else "DONE"),
        round_number=1,
        input_sha=BASE_SHA,
        result_sha=None,
        deadline=1200.0,
        detail="token=ghp_SecretGitHubToken999 worker timeout",
        error_code="WORKER_TIMEOUT",
    )
    ci = SimpleNamespace(
        pr_number=42,
        head_sha=BASE_SHA,
        verdict="FAILURE",
        repair_heads=1,
        pr_checked_at=1100.0,
    )
    observation = SimpleNamespace(
        reason="checks pending", observed_at="2027-01-01T00:00:00Z"
    )
    event = SimpleNamespace(
        event_id=3,
        task_id="SNAP-1",
        previous_status="READY",
        next_status=status,
        action="DISPATCH_BLOCKED",
        sha=BASE_SHA,
        timestamp=1100.0,
    )
    session = Mock()
    session.get.side_effect = [row, ci]
    results = []
    for values in [[], [dispatch], [observation], [event]]:
        result = Mock()
        result.scalars.return_value.all.return_value = values
        result.scalars.return_value.first.return_value = values[0] if values else None
        results.append(result)
    session.execute.side_effect = results
    return session


@pytest.mark.parametrize("status", ["DRAFT", "BLOCKED", "ESCALATED"])
def test_task_snapshot_reader_populates_bounded_task_sources(status):
    session = _snapshot_session(status)
    review = Mock()
    review.execute.return_value = SimpleNamespace(
        context=SimpleNamespace(previous_reviews=(), previous_verdict=None),
        escalation_reason="manual help" if status == "ESCALATED" else None,
    )
    detail = TaskSnapshotReader(session, review).read("SNAP-1")
    assert detail.title == "Snapshot"
    assert detail.ci_summary.pr_number == 42
    assert detail.ci_summary.latest_observation_reason == "checks pending"
    assert len(detail.recent_dispatches) == 1
    assert "ghp_SecretGitHubToken999" not in detail.latest_dispatch.detail
    assert detail.task_events[0].task_id == "SNAP-1"
    if status != "DRAFT":
        assert detail.error_info["code"] == "WORKER_TIMEOUT"
    assert detail.review["escalation_reason"] == (
        "manual help" if status == "ESCALATED" else None
    )
    queries = [
        str(call.args[0].compile(compile_kwargs={"literal_binds": True}))
        for call in session.execute.call_args_list
    ]
    assert "LIMIT 5" in queries[1]
    assert "task_events.task_id = 'SNAP-1'" in queries[-1]
    assert "LIMIT 20" in queries[-1]
    session.commit.assert_not_called()
    session.add.assert_not_called()


@pytest.mark.parametrize("task_id", ["", " ", "../bad", 'bad"query', None])
def test_task_snapshot_reader_rejects_invalid_id_before_database(task_id):
    session = Mock()
    with pytest.raises(BusinessRuleError):
        TaskSnapshotReader(session).read(task_id)
    session.get.assert_not_called()
    session.execute.assert_not_called()


def test_task_snapshot_reader_unknown_and_review_opt_out():
    session = Mock()
    session.get.return_value = None
    review = Mock()
    assert TaskSnapshotReader(session, review).read("UNKNOWN") is None
    review.execute.assert_not_called()
    session = _snapshot_session("DRAFT")
    detail = TaskSnapshotReader(session, review).read("SNAP-1", include_review=False)
    assert detail.review is None
    review.execute.assert_not_called()


@pytest.mark.parametrize(
    "status,dispatch_status",
    [
        ("DRAFT", "DONE"),
        ("BLOCKED", "BLOCKED"),
        ("BLOCKED", "PRE_PUBLISH_BLOCKED"),
        ("ESCALATED", "DONE"),
    ],
)
def test_mcp_task_snapshot_real_reader(monkeypatch, tmp_path, status, dispatch_status):
    monkeypatch.setenv("WFC_AUTH_MODE", "bearer")
    monkeypatch.setenv("WFC_AUTH_TOKEN", "synthetic")
    monkeypatch.setenv("WFC_AUTH0_ALLOWED_SUB", SUBJECT)
    monkeypatch.setenv("WFC_AUTH0_SCOPE", "wfc:workflow")
    monkeypatch.setenv("PG_RUNTIME_DSN", DSN)
    session = _snapshot_session(status, dispatch_status)
    review = Mock()
    review.execute.return_value = SimpleNamespace(
        context=SimpleNamespace(previous_reviews=(), previous_verdict=None),
        escalation_reason="needs owner" if status == "ESCALATED" else None,
    )
    task = TaskDetails(
        task_id="SNAP-1",
        status=WorkflowStatus(status),
        current_head_sha=BASE_SHA,
        priority=100,
        parent_task_id=None,
        max_review_rounds=2,
        completed_review_rounds=1,
        created_at=1000,
        updated_at=1100,
        title="Snapshot",
        description="Contract",
        acceptance_criteria=("AC",),
        definition_of_done="Done",
        repository=REPO,
        branch="task/snapshot",
        base_sha=BASE_SHA,
        requested_effort="medium",
        risk_level="medium",
        require_verified_effort=False,
        context_paths=(),
        allowed_write_paths=(),
        synthetic=False,
        depends_on=(),
        dependencies_met=True,
    )
    task_uc = Mock()
    task_uc.execute.return_value = task
    reader = TaskSnapshotReader(session, review)
    log_path = tmp_path / "controller.jsonl"
    log_path.write_text(
        json.dumps(
            {
                "task_id": "SNAP-1",
                "ts": "1970-01-01T00:18:20Z",
                "message": "ghp_SecretGitHubToken999",
            }
        )
        + "\n"
    )
    github = Mock()
    github.execute = AsyncMock(
        return_value=GitHubPullRequest(
            REPO, 42, BASE_SHA, "open", True, "https://example.invalid/pr/42"
        )
    )
    github_provider = Mock(return_value=(None, github, None))
    monkeypatch.setattr(mcp_server, "techlead_github_provider", github_provider)
    monkeypatch.setattr(
        mcp_server,
        "task_snapshot_provider",
        lambda: nullcontext(
            (reader, task_uc, TaskLogReader(controller_log_path=log_path))
        ),
    )
    mcp = build_mcp_server()
    monkeypatch.setenv("WFC_AUTH_MODE", "auth0")
    token = AccessToken(
        token="synthetic", client_id="test", scopes=["wfc:workflow"], subject=SUBJECT
    )
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        result = asyncio.run(mcp.call_tool("get_task_snapshot", {"task_id": "SNAP-1"}))
        payload = (
            json.loads(result[0][0].text)
            if isinstance(result, tuple)
            else json.loads(result[0].text)
        )
        assert payload["task"]["status"] == status
        assert payload["ci_summary"]["pr_number"] == 42
        assert payload["task_events"][0]["task_id"] == "SNAP-1"
        assert payload["latest_dispatch"] is not None
        assert payload["log_source"] == "jsonl"
        assert len(payload["log_tail"]) == 1
        assert "ghp_SecretGitHubToken999" not in payload["log_tail"][0]["message"]
        assert payload["latest_dispatch"]["status"] == dispatch_status
        github_provider.assert_not_called()
        assert payload["review"]["escalation_reason"] == (
            "needs owner" if status == "ESCALATED" else None
        )
        reader = TaskSnapshotReader(_snapshot_session(status, dispatch_status), review)
        review.reset_mock()
        result = asyncio.run(
            mcp.call_tool(
                "get_task_snapshot",
                {
                    "task_id": "SNAP-1",
                    "include_review": False,
                    "include_diagnostics": False,
                    "include_pr": True,
                },
            )
        )
        payload = (
            json.loads(result[0][0].text)
            if isinstance(result, tuple)
            else json.loads(result[0].text)
        )
        assert "review" not in payload
        assert payload["error_info"] is None
        assert payload["log_tail"] == []
        assert payload["pr"]["head_sha"] == BASE_SHA
        github.execute.assert_awaited_once_with(42)
        review.execute.assert_not_called()
    finally:
        auth_context_var.reset(reset)


def test_task_snapshot_review_findings_and_resolutions_are_redacted():
    finding = ReviewFinding(
        review_id="r1",
        finding_id="f1",
        task_id="SNAP-1",
        severity="high",
        acceptance_criterion="AC1",
        file_path="src/file.py",
        line=2,
        description="ghp_SecretGitHubToken999",
        suggested_correction="fix",
        required_verification="verify",
    )
    previous = PreviousReview(
        review_id="r1",
        task_id="SNAP-1",
        round_number=1,
        base_sha=BASE_SHA,
        reviewed_head_sha=BASE_SHA,
        verdict=WorkflowStatus.ESCALATED,
        summary="owner help",
        requested_effort="medium",
        actual_effort="medium",
        verification_evidence="checked",
        reviewer="reviewer",
        reviewed_at=1000,
        imported_at=None,
        prior_resolutions=(("f0", "ghp_SecretGitHubToken999"),),
        findings=(finding,),
    )
    context = Mock()
    context.execute.return_value = SimpleNamespace(
        task=SimpleNamespace(status=WorkflowStatus.ESCALATED),
        previous_reviews=(previous,),
        previous_verdict=WorkflowStatus.ESCALATED,
    )
    detail = TaskSnapshotReader(
        _snapshot_session("ESCALATED"), GetReviewResultUseCase(context)
    ).read("SNAP-1")
    assert detail.review["verdict"] == "ESCALATED"
    assert detail.review["escalation_reason"] == "owner help"
    assert detail.review["findings"][0]["finding_id"] == "f1"
    assert "ghp_SecretGitHubToken999" not in json.dumps(detail.review)


@pytest.mark.parametrize("status", ["UNKNOWN", "PRE_PUBLISH_BLOCKED"])
def test_task_snapshot_reader_rejects_invalid_persisted_workflow_status(status):
    with pytest.raises(CorruptedPersistenceDataError):
        TaskSnapshotReader(_snapshot_session(status)).read("SNAP-1")


@pytest.mark.parametrize(
    "metadata",
    ["[]", "{", '{"title": 42}', '{"title": "Title", "context_paths": "wrong"}'],
)
def test_task_snapshot_reader_rejects_invalid_persisted_metadata(metadata):
    session = Mock()
    session.get.return_value = SimpleNamespace(metadata_text=metadata)
    with pytest.raises(CorruptedPersistenceDataError):
        TaskSnapshotReader(session).read("SNAP-1")
    session.execute.assert_not_called()


def test_task_snapshot_review_reader_supports_draft_without_review_eligibility_gate():
    session = _snapshot_session("DRAFT")
    row = next(session.get.side_effect)
    session.get.side_effect = None
    session.get.return_value = row
    no_reviews = Mock()
    no_reviews.all.return_value = []
    session.scalars.side_effect = [no_reviews, []]
    use_case = GetReviewResultUseCase(
        GetReviewContextUseCase(TaskSnapshotReviewReader(session))
    )
    result = use_case.execute(GetReviewContextInput("SNAP-1"))
    assert result.context.task.status == WorkflowStatus.DRAFT
    assert result.context.previous_reviews == ()
    assert result.escalation_reason is None
    session.get.assert_called_once_with(Task, "SNAP-1")
    session.commit.assert_not_called()


def test_task_snapshot_lifecycle_poll_avoids_unrelated_queries():
    session = Mock()
    session.get.return_value = SimpleNamespace(
        created_at=1000, updated_at=2000, status="BLOCKED"
    )
    lifecycle = TaskSnapshotReader(session).read_lifecycle("SNAP-1")
    assert (lifecycle.created_at, lifecycle.updated_at, lifecycle.status) == (
        1000,
        2000,
        "BLOCKED",
    )
    session.execute.assert_not_called()
    session.scalars.assert_not_called()
    with pytest.raises(BusinessRuleError):
        TaskSnapshotReader(session).read_lifecycle("../bad")


@pytest.mark.parametrize("tool_name", ["create_task", "update_task", "resume_task"])
def test_mcp_phase_assignment_schema_exposes_key_pattern(tool_name):
    from jsonschema import Draft202012Validator
    from pydantic import TypeAdapter, ValidationError

    from agent_workflow.interfaces.mcp.task_request import PhaseAssignments

    mcp = build_mcp_server()
    tools = asyncio.run(mcp.list_tools())
    tool = next(item for item in tools if item.name == tool_name)
    schema = tool.inputSchema
    assignment_schema = next(
        item
        for item in schema["properties"]["phase_assignments"]["anyOf"]
        if item.get("type") == "object"
    )
    assert "pattern" in assignment_schema["propertyNames"]
    validator = Draft202012Validator(
        {**assignment_schema, "$defs": schema.get("$defs", {})}
    )
    adapter = TypeAdapter(PhaseAssignments)
    valid = {"dev.code": {"agent": "codex-dev"}}
    assert validator.is_valid(valid)
    assert adapter.validate_python(valid)["dev.code"].agent == "codex-dev"
    for key in (
        '"dev.code"',
        "'dev.code'",
        "devcode",
        "dev.code.more",
        " dev.code",
        "Dev.code",
        "dev.code\n",
    ):
        payload = {key: {"agent": "codex-dev"}}
        assert not validator.is_valid(payload)
        with pytest.raises(ValidationError):
            adapter.validate_python(payload)
