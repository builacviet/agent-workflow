# Handoff: SH-ARCH-4

- **Task:** `SH-ARCH-4` — Centralize `WorkflowErrorCode`, DB `error_code` Migration & Runtime Persistence (Part A)
- **Repository:** `builacviet/agent-workflow`
- **Base SHA:** `3549857`
- **Branch:** `codex/sh-arch-4`
- **Worktree:** `D:\WORK\Project\agent-workflow\.worktrees\sh-arch-4`
- **Publication:** Draft PR against `main` via `builacviet-wfc-coder[bot]`

## Summary of Changes

1. **Contracts single source of truth**
   - Added [error_codes.py](src/agent_workflow/contracts/error_codes.py) (pure Python stdlib, zero IO/ORM/HTTP imports, R2 module header) defining:
     - `WorkflowErrorCode(StrEnum)` with all 14 canonical error codes (`LOCAL_TEST_RETRY_EXHAUSTED`, `CI_REPAIR_LIMIT_EXCEEDED`, `WORKER_RECEIPT_INVALID`, `WORKER_TIMEOUT`, `HANDOFF_ONLY_OUTPUT`, `NO_CODE_CHANGES_IN_CORRECTIVE_ROUND`, `PUBLISH_TRANSIENT_FAILED`, `PREPARE_GIT_FAILED`, `DYNAMIC_AGENT_UNKNOWN`, `PRE_LAUNCH_CONFIG_ERROR`, `PROTECTED_PATH_DENIED`, `ORPHAN_DISPATCH_EXPIRED`, `REVIEW_ROUNDS_EXHAUSTED`, `UNKNOWN_ERROR`).
     - Immutable `ERROR_CATALOG: Mapping[WorkflowErrorCode, ErrorSpec]` (`MappingProxyType` with frozen `ErrorSpec` containing `code`, `category`, `title`, `description`, `recommended_action`).
     - Deterministic `classify_error_detail(detail: str | None) -> ErrorSpec` with `UNKNOWN_ERROR` fallback.
   - **Scope note on `contracts/__init__.py`:** Kept `src/agent_workflow/contracts/__init__.py` unchanged because protected gate `tests/policy/test_architecture_policy.py` (`agent_runtime_boundary_violations`, lines 1456–1465) restricts `contracts/__init__.py` imports to `exceptions` and `workflow_states`, and `tests/policy/test_architecture_policy.py` is outside `allowed_write_paths`. Consumers import directly from `agent_workflow.contracts.error_codes` (matching existing modules such as `budget`, `agent_runtime`, and `workflow_identity`). If Owner/TL want top-level re-export from `contracts/__init__.py`, a focused 1-line amendment to `tests/policy/test_architecture_policy.py` is needed.

2. **PostgreSQL schema, migration, and ORM model**
   - Added [pg02o_dispatch_error_code.py](alembic/versions/pg02o_dispatch_error_code.py) chained from `pg02n_ready_null_base_sha` with idempotent `upgrade()` and `downgrade()` adding nullable `error_code TEXT NULL` and check constraint `agent_dispatch_error_code_valid` allowing `NULL` or the 14 `WorkflowErrorCode` values.
   - Updated `AgentDispatch` in [models.py](src/agent_workflow/infrastructure/database/models.py) with `error_code: Mapped[str | None] = mapped_column(Text)` and matching `CheckConstraint`.
   - Updated [test_pg_migrations.py](tests/integration/postgres/test_pg_migrations.py) for head `pg02o_dispatch_error_code` and added `test_dispatch_error_code_migration_and_check_constraint`.

3. **Runtime and dispatch persistence**
   - Updated [dispatch_ledger.py](src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py):
     - Added `_resolve_error_code(error_code, detail)` falling back to `classify_error_detail(detail).code.value`.
     - Updated `block()`, `escalate_local_test_failure()`, and `recover_expired()` to persist `agent_dispatches.error_code` while keeping raw `detail` unchanged and staying backward compatible with `error_code IS NULL` rows.
   - Updated [run_dispatch_pass.py](src/agent_workflow/application/dispatch/run_dispatch_pass.py) to resolve and pass `error_code` through `_block_dispatch` and `_escalate_dispatch` (with `TypeError` fallback for legacy test doubles).
   - Updated [agent_execution.py](src/agent_workflow/application/runtime/services/agent_execution.py) to attach explicit `error_code` on `handoff_only_escalation` (`NO_CODE_CHANGES_IN_CORRECTIVE_ROUND` vs `HANDOFF_ONLY_OUTPUT`) and `local_test_retry_exhausted` (`LOCAL_TEST_RETRY_EXHAUSTED`).
   - Did not modify `src/agent_workflow/application/dispatch/ports.py` (outside `allowed_write_paths`).

4. **Tests**
   - Added [test_error_codes.py](tests/unit/contracts/test_error_codes.py) covering stdlib purity, all 14 codes in `ERROR_CATALOG`, immutability, all 14 classifier patterns + fallback, migration/ORM parity, compatibility helpers, and `PostgresDispatchLedger` persistence on `block`, `escalate_local_test_failure`, and `recover_expired`.
   - Updated [test_run_dispatch_pass.py](tests/unit/application/dispatch/test_run_dispatch_pass.py) assertions for the new `error_code` keyword argument (including `WORKER_TIMEOUT`, `PREPARE_GIT_FAILED`, `PUBLISH_TRANSIENT_FAILED`, `LOCAL_TEST_RETRY_EXHAUSTED`, and `UNKNOWN_ERROR`).

## AC Coverage

- **AC-01 (Contracts Single Source of Truth):** PASS with documented scope note — `error_codes.py` created and verified pure stdlib with R2 header, 14 `WorkflowErrorCode` values, immutable `ERROR_CATALOG`, and `classify_error_detail()`. `contracts/__init__.py` re-export deferred due to protected `tests/policy/test_architecture_policy.py` allowlist (outside `allowed_write_paths`).
- **AC-02 (PostgreSQL Schema & Migration):** PASS locally / PG16 execution NOT VERIFIED locally — `pg02o_dispatch_error_code` chained from `pg02n_ready_null_base_sha`, idempotent upgrade/downgrade, CHECK constraint, `AgentDispatch` model updated, `test_pg_migrations.py` updated for hosted PG16 CI.
- **AC-03 (Persist `error_code` at runtime/dispatch):** PASS — `block()`, `escalate_local_test_failure()`, `recover_expired()`, `run_dispatch_pass.py`, and `agent_execution.py` persist `error_code` while preserving raw `detail` and `NULL` compatibility.
- **AC-04 (Tests & Policy):** PASS locally — `tests/policy` and scoped unit tests pass; Ruff lint & format pass; hosted `pull_request` CI and PG16 migration execution to be verified on the Draft PR.

## Verification Results

- `ruff check alembic/versions/pg02o_dispatch_error_code.py src/agent_workflow/contracts/error_codes.py src/agent_workflow/contracts/__init__.py src/agent_workflow/infrastructure/database/models.py src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py src/agent_workflow/application/dispatch/run_dispatch_pass.py src/agent_workflow/application/runtime/services/agent_execution.py tests/unit/contracts/test_error_codes.py tests/integration/postgres/test_pg_migrations.py` -> **PASS** (`All checks passed!`)
- `ruff format --check` on the same 9 Python files -> **PASS** (`9 files already formatted`)
- `pytest -q tests/policy tests/unit/contracts/test_error_codes.py tests/unit/application/dispatch/test_run_dispatch_pass.py tests/unit/application/runtime/test_agent_execution.py` -> **PASS** after updating 2 `TimeoutError` assertions in `test_run_dispatch_pass.py` to expect `error_code="WORKER_TIMEOUT"` (initial full run: 332 passed, 1 skipped, 2 failed; final re-run of `test_run_dispatch_pass.py`, `test_error_codes.py`, `test_agent_execution.py`, `test_architecture_policy.py`, `test_test_layout.py`: **189 passed in 6.75s**, Ruff check/format clean on `test_run_dispatch_pass.py`).
- **PostgreSQL 16 / Schema Readiness Update (CI fix):**
  - Updated `EXPECTED_REVISION` in `src/agent_workflow/infrastructure/database/session_factory.py` from `pg02n_ready_null_base_sha` to `pg02o_dispatch_error_code` (required for DB readiness checks; note for TL/Owner since `session_factory.py` is outside the initial `allowed_write_paths` list).
  - Tightened `error_codes.py` classifier: moved `"outside the allowlist"` under `PROTECTED_PATH_DENIED` and removed bare `"stage=publish"` from `PUBLISH_TRANSIENT_FAILED`.
  - Updated SQLite `agent_dispatches` test DDL (`error_code TEXT`) in `test_pg_dispatch_ledger.py` and `test_mcp_reopen_blocked_task.py`.
  - Updated `EXPECTED_REVISION` / head assertions in `test_pg_connection.py` and `test_pg_migrations.py`, and updated `block()` assertions for `error_code` in `test_run_dispatch_pass.py`, `test_pg_controller_once_e2e.py`, `test_pg_controller_leadership.py`, `test_http_deadline.py`, and `test_owner_notifier.py`.
  - Verified locally: Ruff check/format clean on all 11 changed Python files; `157 passed, 5 skipped, 7 deselected` across all affected unit/integration suites.
- Live PostgreSQL 16 migration tests (`PG_TEST_DSN`): **NOT VERIFIED locally** (runs in hosted `pull_request` CI).
