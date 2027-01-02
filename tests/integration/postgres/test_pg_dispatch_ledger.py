"""Offline unit tests for PostgresDispatchLedger.claim() replay and retry rules."""

from __future__ import annotations

import json
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from agent_workflow.application.exceptions import (
    CorruptedPersistenceDataError,
    RuntimeAdmissionError,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.infrastructure.database.models import (
    AgentDispatch,
    AgentExecutionEvidence,
    Task,
    TaskEvent,
)
from agent_workflow.infrastructure.database.repositories import dispatch_ledger
from agent_workflow.infrastructure.database.repositories.dispatch_ledger import (
    PostgresDispatchLedger,
)

BASE_SHA = "a" * 40
RESULT_SHA = "b" * 40
IDENTITY = DispatchIdentity(1, 2, "fixture-app", 123)
OTHER_IDENTITY = DispatchIdentity(9, 10, "other-app", 456)


class _SqliteCompatSession(Session):
    """Ignore PostgreSQL-only advisory lock calls in offline SQLite unit tests."""

    def execute(self, statement, *args, **kwargs):
        if "pg_advisory_xact_lock" in str(statement) or str(statement).startswith(
            "SET TRANSACTION"
        ):
            return None
        return super().execute(statement, *args, **kwargs)


class _SqliteFactory:
    def __init__(self, engine) -> None:
        self._engine = engine

    @contextmanager
    def get_scoped_session(self):
        with _SqliteCompatSession(self._engine) as session:
            yield session


class _SimpleUoW:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._should_commit = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, _exc, _tb):
        if exc_type is None and self._should_commit:
            self._session.commit()
        else:
            self._session.rollback()
        return False

    def commit(self) -> None:
        self._should_commit = True


@pytest.fixture
def ledger_env(monkeypatch):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE tasks ("
                "task_id TEXT PRIMARY KEY, "
                "metadata TEXT NOT NULL DEFAULT '{}', "
                "repository TEXT NOT NULL, "
                "branch TEXT, "
                "base_sha TEXT, "
                "requested_effort TEXT NOT NULL DEFAULT 'high', "
                "require_verified_effort INTEGER NOT NULL DEFAULT 1, "
                "max_review_rounds INTEGER NOT NULL DEFAULT 2, "
                "status TEXT NOT NULL, "
                "current_head_sha TEXT, "
                "completed_review_rounds INTEGER NOT NULL DEFAULT 0, "
                "created_at REAL NOT NULL DEFAULT 0.0, "
                "updated_at REAL NOT NULL DEFAULT 0.0, "
                "priority INTEGER NOT NULL DEFAULT 100, "
                "parent_task_id TEXT"
                ")"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE task_events ("
                "event_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "task_id TEXT NOT NULL, "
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
                "CREATE TABLE task_dependencies ("
                "task_id TEXT NOT NULL, "
                "depends_on_task_id TEXT NOT NULL, "
                "PRIMARY KEY (task_id, depends_on_task_id)"
                ")"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE agent_dispatches ("
                "dispatch_id TEXT PRIMARY KEY, "
                "github_app_id INTEGER, "
                "github_installation_id INTEGER, "
                "github_app_slug TEXT, "
                "github_bot_id INTEGER, "
                "role TEXT NOT NULL, "
                "phase TEXT NOT NULL, "
                "subject_type TEXT NOT NULL, "
                "subject_id TEXT NOT NULL, "
                "subject_version TEXT NOT NULL, "
                "task_id TEXT, "
                "round_number INTEGER, "
                "input_sha TEXT, "
                "status TEXT NOT NULL, "
                "slot INTEGER, "
                "deadline REAL NOT NULL, "
                "result_sha TEXT, "
                "detail TEXT NOT NULL DEFAULT '', "
                "error_code TEXT"
                ")"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE agent_execution_evidence ("
                "dispatch_id TEXT PRIMARY KEY, "
                "evidence_kind TEXT NOT NULL, "
                "trusted_writer TEXT NOT NULL, "
                "task_id TEXT, "
                "input_sha TEXT, "
                "runtime_name TEXT, "
                "declared_runtime_version TEXT, "
                "observed_image_id TEXT, "
                "inference_telemetry TEXT, "
                "tested_digest TEXT, "
                "published_head_sha TEXT, "
                "recorded_at REAL NOT NULL"
                ")"
            )
        )

    monkeypatch.setattr(dispatch_ledger, "SqlAlchemyUnitOfWork", _SimpleUoW)
    factory = _SqliteFactory(engine)

    with Session(engine) as session:
        session.add(
            Task(
                task_id="T-REPLAY",
                metadata_text='{"title":"Dispatch fixture"}',
                repository=REPOSITORY,
                branch="codex/t-replay",
                base_sha=BASE_SHA,
                requested_effort="high",
                require_verified_effort=1,
                status="READY",
                current_head_sha=None,
                completed_review_rounds=0,
                created_at=1.0,
                updated_at=1.0,
                priority=100,
            )
        )
        session.commit()

    ledger = PostgresDispatchLedger(
        factory,
        role="dev",
        phase="code",
        identity=IDENTITY,
        clock=lambda: 1000.0,
    )
    try:
        yield ledger, engine
    finally:
        engine.dispose()


def _seed_dispatch(
    engine,
    *,
    dispatch_id: str,
    status: str,
    slot: int | None = None,
    result_sha: str | None = None,
    identity: DispatchIdentity = IDENTITY,
    with_evidence: bool = False,
    deadline: float = 1060.0,
    detail: str = "",
) -> None:
    with Session(engine) as session:
        session.add(
            AgentDispatch(
                dispatch_id=dispatch_id,
                github_app_id=identity.app_id,
                github_installation_id=identity.installation_id,
                github_app_slug=identity.app_slug,
                github_bot_id=identity.bot_id,
                role="dev",
                phase="code",
                subject_type="task",
                subject_id="T-REPLAY",
                subject_version=f"0:{BASE_SHA}",
                task_id="T-REPLAY",
                round_number=0,
                input_sha=BASE_SHA,
                status=status,
                slot=slot,
                deadline=deadline,
                result_sha=result_sha,
                detail=detail,
            )
        )
        if with_evidence:
            session.add(
                AgentExecutionEvidence(
                    dispatch_id=dispatch_id,
                    evidence_kind="dev_runtime",
                    trusted_writer="host",
                    task_id="T-REPLAY",
                    input_sha=BASE_SHA,
                    runtime_name="codex",
                    declared_runtime_version="1.0",
                    observed_image_id=None,
                    inference_telemetry="UNVERIFIED",
                    tested_digest="d" * 64,
                    published_head_sha=RESULT_SHA,
                    recorded_at=1000.0,
                )
            )
        session.commit()


@pytest.mark.parametrize(
    ("detail", "expected_status", "expected_slot"),
    [
        ("PRE_LAUNCH", "PRE_PUBLISH_BLOCKED", None),
        ("", "BLOCKED", 1),
    ],
)
def test_recover_expired_dispatch_syncs_task_and_releases_only_prelaunch_slot(
    ledger_env, detail, expected_status, expected_slot, monkeypatch
):
    monkeypatch.setattr(
        dispatch_ledger.transaction_options,
        "set_workflow_query_timeout",
        lambda *_: None,
    )
    ledger, engine = ledger_env
    dispatch_id = "f" * 32
    _seed_dispatch(
        engine,
        dispatch_id=dispatch_id,
        status="ACTIVE",
        slot=1,
        deadline=10.0,
        detail=detail,
    )

    stale = ledger.list_expired_active(now=100.0, grace_seconds=60.0)
    assert [(row.dispatch_id, row.task_id) for row in stale] == [
        (dispatch_id, "T-REPLAY")
    ]
    assert (
        ledger.recover_expired(dispatch_id, now=100.0, grace_seconds=60.0)
        == expected_status
    )
    assert ledger.recover_expired(dispatch_id, now=100.0, grace_seconds=60.0) is None

    with Session(engine) as session:
        dispatch = session.get(AgentDispatch, dispatch_id)
        task = session.get(Task, "T-REPLAY")
        events = session.query(TaskEvent).filter_by(task_id="T-REPLAY").all()
    assert (dispatch.status, dispatch.slot) == (expected_status, expected_slot)
    assert task.status == "BLOCKED"
    assert [event.action for event in events] == ["ORPHAN_DISPATCH_RECOVERED"]


def test_claim_retries_unpublished_acknowledged_dispatch_and_preserves_history(
    ledger_env,
):
    ledger, engine = ledger_env
    first_id = "1" * 32
    _seed_dispatch(engine, dispatch_id=first_id, status="ACKNOWLEDGED")

    retry = ledger.claim({"T-REPLAY"}, 60)
    assert retry is not None
    assert retry.dispatch_id != first_id
    assert retry.task_id == "T-REPLAY"
    assert retry.input_sha == BASE_SHA
    assert retry.round_number == 0

    with Session(engine) as session:
        rows = (
            session.query(
                AgentDispatch.dispatch_id, AgentDispatch.status, AgentDispatch.slot
            )
            .filter(AgentDispatch.task_id == "T-REPLAY")
            .order_by(AgentDispatch.status)
            .all()
        )
    assert rows == [
        (first_id, "ACKNOWLEDGED", None),
        (retry.dispatch_id, "ACTIVE", 1),
    ]


def test_claim_consumes_retry_publish_intent_once(ledger_env):
    ledger, engine = ledger_env
    with Session(engine) as session:
        task = session.get(Task, "T-REPLAY")
        task.metadata_text = (
            '{"title":"Dispatch fixture","resume_mode":"retry_publish"}'
        )
        session.commit()

    claim = ledger.claim({"T-REPLAY"}, 60)

    assert claim is not None
    assert claim.resume_mode == "retry_publish"
    with Session(engine) as session:
        task = session.get(Task, "T-REPLAY")
        assert "resume_mode" not in json.loads(task.metadata_text)
        assert json.loads(task.metadata_text)["title"] == "Dispatch fixture"


@pytest.mark.parametrize(
    ("status", "slot", "result_sha", "with_evidence"),
    [
        ("DONE", None, RESULT_SHA, True),
        ("DONE", None, None, False),
        ("ACKNOWLEDGED", None, RESULT_SHA, False),
        ("ACKNOWLEDGED", None, None, True),
        ("BLOCKED", None, None, False),
        ("ACTIVE", None, None, False),
    ],
)
def test_claim_blocks_replay_for_done_active_blocked_or_published_acknowledged(
    ledger_env, status, slot, result_sha, with_evidence
):
    ledger, engine = ledger_env
    _seed_dispatch(
        engine,
        dispatch_id="2" * 32,
        status=status,
        slot=slot,
        result_sha=result_sha,
        with_evidence=with_evidence,
    )

    assert ledger.claim({"T-REPLAY"}, 60) is None


def test_claim_keeps_identity_binding_check_on_acknowledged_history(ledger_env):
    ledger, engine = ledger_env
    _seed_dispatch(
        engine,
        dispatch_id="3" * 32,
        status="ACKNOWLEDGED",
        identity=OTHER_IDENTITY,
    )

    with pytest.raises(
        RuntimeAdmissionError, match="dispatch identity conflicts with task history"
    ):
        ledger.claim({"T-REPLAY"}, 60)


@pytest.mark.parametrize(
    ("status", "eligible"),
    [("APPROVED", False), ("CANCELLED", False), ("MERGED", True)],
)
def test_dependency_gate_requires_merged_task(ledger_env, status, eligible):
    ledger, engine = ledger_env
    with Session(engine) as session:
        session.add(
            Task(
                task_id="DEP",
                metadata_text='{"title":"Dispatch fixture"}',
                repository=REPOSITORY,
                branch="codex/dep",
                base_sha=BASE_SHA,
                requested_effort="high",
                require_verified_effort=1,
                status=status,
                current_head_sha=RESULT_SHA,
                created_at=1.0,
                updated_at=1.0,
            )
        )
        session.execute(
            text(
                "INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (:task, :dep)"
            ),
            {"task": "T-REPLAY", "dep": "DEP"},
        )
        session.commit()
    assert (ledger.claim({"T-REPLAY"}, 60) is not None) is eligible


@pytest.mark.parametrize(
    "metadata",
    [
        '{"title":"X","extra":true}',
        json.dumps(
            {"title": "X", "phase_assignments": {'"dev.code"': {"agent": "dev"}}}
        ),
        '{"title":"X","phase_assignments":{"dev.code":{"agent":42}}}',
        '{"title":"X","require_verified_effort":1}',
    ],
)
def test_claim_rejects_invalid_task_metadata_without_committing(ledger_env, metadata):
    ledger, engine = ledger_env
    with Session(engine) as session:
        task = session.get(Task, "T-REPLAY")
        task.metadata_text = metadata
        session.commit()
    with pytest.raises(CorruptedPersistenceDataError):
        ledger.claim({"T-REPLAY"}, 60)
    with Session(engine) as session:
        assert session.get(Task, "T-REPLAY").status == "READY"
        assert session.query(AgentDispatch).count() == 0
