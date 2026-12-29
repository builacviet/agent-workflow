"""Unit tests for canonical WorkflowErrorCode catalog, classifier, and persistence."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent_workflow.application.dispatch.run_dispatch_pass import (
    _block_dispatch,
    _escalate_dispatch,
    _resolve_exception_error_code,
)
from agent_workflow.contracts.error_codes import (
    ERROR_CATALOG,
    ErrorSpec,
    WorkflowErrorCode,
    classify_error_detail,
)
from agent_workflow.infrastructure.database.models import AgentDispatch
from agent_workflow.infrastructure.database.repositories.dispatch_ledger import (
    _resolve_error_code,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


EXPECTED_CODES = {
    "LOCAL_TEST_RETRY_EXHAUSTED",
    "CI_REPAIR_LIMIT_EXCEEDED",
    "WORKER_RECEIPT_INVALID",
    "WORKER_TIMEOUT",
    "HANDOFF_ONLY_OUTPUT",
    "NO_CODE_CHANGES_IN_CORRECTIVE_ROUND",
    "PUBLISH_TRANSIENT_FAILED",
    "PREPARE_GIT_FAILED",
    "DYNAMIC_AGENT_UNKNOWN",
    "PRE_LAUNCH_CONFIG_ERROR",
    "PROTECTED_PATH_DENIED",
    "ORPHAN_DISPATCH_EXPIRED",
    "REVIEW_ROUNDS_EXHAUSTED",
    "UNKNOWN_ERROR",
}


def test_error_codes_module_is_pure_stdlib() -> None:
    module_path = REPO_ROOT / "src" / "agent_workflow" / "contracts" / "error_codes.py"
    tree = ast.parse(module_path.read_text(encoding="utf-8"))
    allowed = {"__future__", "collections.abc", "dataclasses", "enum", "types"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert imported <= allowed


def test_catalog_covers_all_14_codes_and_is_immutable() -> None:
    assert {code.value for code in WorkflowErrorCode} == EXPECTED_CODES
    assert len(WorkflowErrorCode) == 14
    assert set(ERROR_CATALOG.keys()) == set(WorkflowErrorCode)

    for code, spec in ERROR_CATALOG.items():
        assert isinstance(spec, ErrorSpec)
        assert spec.code is code
        assert spec.category.strip()
        assert spec.title.strip()
        assert spec.description.strip()
        assert spec.recommended_action.strip()

    with pytest.raises(TypeError):
        ERROR_CATALOG[WorkflowErrorCode.UNKNOWN_ERROR] = ERROR_CATALOG[  # type: ignore[index]
            WorkflowErrorCode.WORKER_TIMEOUT
        ]

    sample = ERROR_CATALOG[WorkflowErrorCode.WORKER_TIMEOUT]
    with pytest.raises(AttributeError):
        sample.title = "mutated"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        (
            "local_test_retry_exhausted: pytest failed",
            WorkflowErrorCode.LOCAL_TEST_RETRY_EXHAUSTED,
        ),
        (
            "CI repair limit exceeded after 2 rounds",
            WorkflowErrorCode.CI_REPAIR_LIMIT_EXCEEDED,
        ),
        (
            "stage=code error=RuntimeContractError: invalid worker receipt",
            WorkflowErrorCode.WORKER_RECEIPT_INVALID,
        ),
        (
            "stage=code error=TimeoutError: worker timed out after 1800s",
            WorkflowErrorCode.WORKER_TIMEOUT,
        ),
        (
            "stage=test error=RuntimeExecutionError: runtime deadline or output budget exceeded",
            WorkflowErrorCode.WORKER_TIMEOUT,
        ),
        (
            "handoff_only_output: coder modified only .handoff/T-1.md",
            WorkflowErrorCode.HANDOFF_ONLY_OUTPUT,
        ),
        (
            "no_code_changes_in_corrective_round: coder modified only .handoff/T-1.md",
            WorkflowErrorCode.NO_CODE_CHANGES_IN_CORRECTIVE_ROUND,
        ),
        (
            "stage=publish error=RuntimeExecutionError: transient GitHub 502",
            WorkflowErrorCode.PUBLISH_TRANSIENT_FAILED,
        ),
        (
            "stage=prepare error=RuntimeExecutionError: git worktree checkout failed",
            WorkflowErrorCode.PREPARE_GIT_FAILED,
        ),
        (
            "PRE_LAUNCH | unknown agent 'mystery-bot'",
            WorkflowErrorCode.DYNAMIC_AGENT_UNKNOWN,
        ),
        (
            "PRE_LAUNCH | invalid config for runtime",
            WorkflowErrorCode.PRE_LAUNCH_CONFIG_ERROR,
        ),
        (
            "protected path denied: alembic/versions/foo.py",
            WorkflowErrorCode.PROTECTED_PATH_DENIED,
        ),
        (
            "ORPHAN_DISPATCH_RECOVERED after lease expired",
            WorkflowErrorCode.ORPHAN_DISPATCH_EXPIRED,
        ),
        (
            "REVIEW_ROUNDS_EXHAUSTED: completed_review_rounds reached limit",
            WorkflowErrorCode.REVIEW_ROUNDS_EXHAUSTED,
        ),
        (
            "UNKNOWN_ERROR",
            WorkflowErrorCode.UNKNOWN_ERROR,
        ),
        (
            "something completely unrecognized happened",
            WorkflowErrorCode.UNKNOWN_ERROR,
        ),
        (None, WorkflowErrorCode.UNKNOWN_ERROR),
        ("", WorkflowErrorCode.UNKNOWN_ERROR),
        ("   \n\t  ", WorkflowErrorCode.UNKNOWN_ERROR),
    ],
)
def test_classify_error_detail(detail: str | None, expected: WorkflowErrorCode) -> None:
    spec = classify_error_detail(detail)
    assert spec.code is expected
    assert spec == ERROR_CATALOG[expected]


def test_migration_and_orm_match_error_code_enum() -> None:
    migration_path = REPO_ROOT / "alembic" / "versions" / "pg02o_dispatch_error_code.py"
    spec = importlib.util.spec_from_file_location("pg02o_test_module", migration_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.revision == "pg02o_dispatch_error_code"
    assert module.down_revision == "pg02n_ready_null_base_sha"
    assert set(module._VALID_ERROR_CODES) == EXPECTED_CODES

    column = AgentDispatch.__table__.c["error_code"]
    assert column.nullable is True
    constraint_names = {c.name for c in AgentDispatch.__table__.constraints}
    assert "agent_dispatch_error_code_valid" in constraint_names


def test_resolve_error_code_and_dispatch_helpers() -> None:
    assert (
        _resolve_error_code(WorkflowErrorCode.WORKER_TIMEOUT, "anything")
        == "WORKER_TIMEOUT"
    )
    assert _resolve_error_code("PREPARE_GIT_FAILED", "anything") == "PREPARE_GIT_FAILED"
    assert (
        _resolve_error_code("NOT_A_REAL_CODE", "invalid worker receipt")
        == "WORKER_RECEIPT_INVALID"
    )
    assert _resolve_error_code(None, "no details match") == "UNKNOWN_ERROR"

    exc = RuntimeError("boom")
    setattr(exc, "error_code", "HANDOFF_ONLY_OUTPUT")
    assert _resolve_exception_error_code(exc, "unmatched") == "HANDOFF_ONLY_OUTPUT"
    assert (
        _resolve_exception_error_code(RuntimeError("x"), "worker timed out")
        == "WORKER_TIMEOUT"
    )
    timeout_exc = RuntimeError("unmatched")
    from agent_workflow.infrastructure.runtime.sandbox import (
        _attach_container_failure_meta,
    )

    _attach_container_failure_meta(
        timeout_exc,  # type: ignore[arg-type]
        returncode=124,
        duration_ms=1000.0,
        raw_tail=b"",
        timed_out=True,
    )
    assert getattr(timeout_exc, "error_code", None) == "WORKER_TIMEOUT"
    assert _resolve_exception_error_code(timeout_exc, "unmatched") == "WORKER_TIMEOUT"

    calls: list[tuple[str, dict[str, object]]] = []

    class ModernLedger:
        def block(
            self,
            dispatch_id: str,
            detail: str | None = None,
            *,
            pre_publish: bool = False,
            error_code: str | None = None,
        ) -> None:
            calls.append(
                (
                    "block",
                    {
                        "dispatch_id": dispatch_id,
                        "detail": detail,
                        "pre_publish": pre_publish,
                        "error_code": error_code,
                    },
                )
            )

        def escalate_local_test_failure(
            self,
            dispatch_id: str,
            task_id: str,
            detail: str,
            *,
            error_code: str | None = None,
        ) -> None:
            calls.append(
                (
                    "escalate",
                    {
                        "dispatch_id": dispatch_id,
                        "task_id": task_id,
                        "detail": detail,
                        "error_code": error_code,
                    },
                )
            )

    ledger = ModernLedger()
    _block_dispatch(
        ledger,  # type: ignore[arg-type]
        "d1",
        "detail",
        pre_publish=True,
        error_code="PREPARE_GIT_FAILED",
    )
    _escalate_dispatch(
        ledger,  # type: ignore[arg-type]
        "d1",
        "t1",
        "local_test_retry_exhausted",
        error_code="LOCAL_TEST_RETRY_EXHAUSTED",
    )
    assert calls[0][1]["error_code"] == "PREPARE_GIT_FAILED"
    assert calls[1][1]["error_code"] == "LOCAL_TEST_RETRY_EXHAUSTED"

    legacy_calls: list[tuple[object, ...]] = []

    class LegacyLedger:
        def block(self, dispatch_id: str, detail: str | None = None) -> None:
            legacy_calls.append(("block", dispatch_id, detail))

        def escalate_local_test_failure(
            self, dispatch_id: str, task_id: str, detail: str
        ) -> None:
            legacy_calls.append(("escalate", dispatch_id, task_id, detail))

    legacy = LegacyLedger()
    _block_dispatch(
        legacy,  # type: ignore[arg-type]
        "d2",
        "detail",
        pre_publish=True,
        error_code="WORKER_TIMEOUT",
    )
    _escalate_dispatch(
        legacy,  # type: ignore[arg-type]
        "d2",
        "t2",
        "reason",
        error_code="HANDOFF_ONLY_OUTPUT",
    )
    assert legacy_calls == [
        ("block", "d2", "detail"),
        ("escalate", "d2", "t2", "reason"),
    ]


def test_dispatch_ledger_persists_error_code_on_block_escalate_and_recover() -> None:
    from contextlib import nullcontext

    from agent_workflow.domain.dispatch.identity import DispatchIdentity
    from agent_workflow.infrastructure.database.repositories.dispatch_ledger import (
        PostgresDispatchLedger,
    )

    row = SimpleNamespace(
        dispatch_id="a" * 32,
        task_id="T-1",
        role="dev",
        phase="code",
        status="ACTIVE",
        slot=1,
        deadline=10.0,
        detail="",
        error_code=None,
    )
    task = SimpleNamespace(
        task_id="T-1",
        status="IN_PROGRESS",
        current_head_sha=None,
        updated_at=0.0,
    )

    class FakeResult:
        def __init__(self, obj: object) -> None:
            self._obj = obj

        def scalar_one_or_none(self) -> object:
            return self._obj

    class FakeSession:
        def __init__(self) -> None:
            self.added: list[object] = []
            self.flushed = False

        def execute(self, statement: object) -> FakeResult:
            stmt = str(statement)
            if "FROM tasks" in stmt:
                return FakeResult(task)
            return FakeResult(row)

        def add(self, obj: object) -> None:
            self.added.append(obj)

        def is_modified(self, _obj: object) -> bool:
            return True

        def flush(self) -> None:
            self.flushed = True

    class FakeUoW:
        def __init__(self, _session: object) -> None:
            self.committed = False

        def __enter__(self) -> FakeUoW:
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

        def commit(self) -> None:
            self.committed = True

    session = FakeSession()
    factory = SimpleNamespace(get_scoped_session=lambda: nullcontext(session))
    ledger = PostgresDispatchLedger(
        factory,  # type: ignore[arg-type]
        role="dev",
        phase="code",
        identity=DispatchIdentity(1, 2, "fixture-app", 123),
        clock=lambda: 100.0,
    )

    with patch(
        "agent_workflow.infrastructure.database.repositories.dispatch_ledger.SqlAlchemyUnitOfWork",
        FakeUoW,
    ):
        ledger.block("a" * 32, "stage=code error=TimeoutError: worker timed out")
        assert row.error_code == "WORKER_TIMEOUT"

        row.slot = 1
        row.status = "ACTIVE"
        task.status = "IN_PROGRESS"
        ledger.escalate_local_test_failure(
            "a" * 32, "T-1", "handoff_only_output: coder modified only .handoff/T-1.md"
        )
        assert row.error_code == "HANDOFF_ONLY_OUTPUT"

        row.slot = 1
        row.status = "ACTIVE"
        row.detail = ""
        row.deadline = 10.0
        task.status = "IN_PROGRESS"
        ledger.recover_expired("a" * 32, now=500.0, grace_seconds=60.0)
        assert row.error_code == "ORPHAN_DISPATCH_EXPIRED"
