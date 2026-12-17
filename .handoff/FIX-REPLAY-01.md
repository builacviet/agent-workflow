# FIX-REPLAY-01 — Coder Handoff

## Summary
- **Task ID:** `FIX-REPLAY-01`
- **Repository:** `builacviet/agent-workflow`
- **Base SHA (`main`):** `db07ead1c7b25e4140f5922a9e9785f5c38f4d4c`
- **Branch:** `codex/fix-replay-01`
- **Risk Level:** `HIGH` (Owner-approved Option B migration/model changes + narrow scope amendments for `session_factory.py`, `tests/test_pg_connection.py`, and `tests/unit/application/ci/test_track_ci_task.py`)
- **Objective:**
  1. Allow clean retry with a fresh `dispatch_id` after an Operator/TL explicitly runs `reopen_blocked_task` (moving an unpublished failed dispatch to `ACKNOWLEDGED`), while preserving full audit history in `agent_dispatches` and strict replay protection for `ACTIVE`, `BLOCKED`, `DONE`, and already-published/evidenced dispatches.
  2. Allow Round-2+ CI tracking to update `head_sha` on the same PR when the task transitions to `READY_IN_REVIEW` with a new `current_head_sha`, resetting `verdict` to `BLOCKED` and preserving historical `CIObservation` rows.

## AC-to-Code & Test Mapping

| AC | Status | Changed Files | Tests |
| --- | --- | --- | --- |
| **AC-01** (PostgreSQL partial unique indexes — Option B) | PASS (metadata/unit verified locally; live PG16 suite runs in hosted `pull_request` CI) | `alembic/versions/pg02g_partial_dispatch_replay.py`, `src/agent_workflow/infrastructure/database/models.py`, `src/agent_workflow/infrastructure/database/session_factory.py` (amended) | `tests/test_pg_migrations.py` (`test_partial_dispatch_replay_model_and_migration_metadata`, `test_partial_dispatch_replay_upgrade_and_downgrade`, `test_postgres_baseline_tables_and_version`), `tests/test_pg_connection.py` (amended) |
| **AC-02** (Clean retry in `PostgresDispatchLedger.claim()`) | PASS (offline unit verified locally; live PG16 suite runs in hosted `pull_request` CI) | `src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py` | `tests/test_pg_dispatch_ledger.py` (`test_claim_retries_unpublished_acknowledged_dispatch_and_preserves_history`, `test_claim_blocks_replay_for_done_active_blocked_or_published_acknowledged`, `test_claim_keeps_identity_binding_check_on_acknowledged_history`), `tests/test_pg_dispatch_adapter.py` |
| **AC-03** (Round-2+ CI tracking HEAD update on same PR) | PASS (unit verified locally; live PG16 suite passed in prior CI run and re-runs on updated HEAD) | `src/agent_workflow/domain/ci_tracking.py`, `src/agent_workflow/infrastructure/database/repositories/ci_state_repository.py` | `tests/test_pg_ci_state.py` (`test_ci_tracking_use_case_load_decide_write_atomically`, `test_ci_state_repository_track_inserts_or_rebinds_existing_binding`, `test_authorized_binding_and_exact_identity`), `tests/unit/application/ci/test_track_ci_task.py` (amended: removed obsolete `HEAD differs` rejection, added `test_track_rebinds_new_head_on_same_pr`) |
| **AC-04** (Tests, Handoff, Quality Gates) | PASS (local Ruff/architecture/offline pytest passed; live PG16 tests pending hosted `pull_request` CI) | `.handoff/FIX-REPLAY-01.md` + test files above | See Verification Commands below |

## Verification Commands & Observed Results

Environment: Windows, Python 3.12.10, Ruff 0.17.0, worktree `.worktrees/fix-replay-01` (`PG_TEST_DSN` not set locally; live PostgreSQL 16 tests are skipped locally and execute in hosted `pull_request` CI).

| Check | Command | Exit Code | Result |
| --- | --- | --- | --- |
| Ruff lint | `ruff check alembic/versions/pg02g_partial_dispatch_replay.py src/agent_workflow/infrastructure/database/models.py src/agent_workflow/infrastructure/database/session_factory.py src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py src/agent_workflow/domain/ci_tracking.py src/agent_workflow/infrastructure/database/repositories/ci_state_repository.py tests/test_pg_migrations.py tests/test_pg_connection.py tests/test_pg_dispatch_adapter.py tests/test_pg_dispatch_ledger.py tests/test_pg_ci_state.py tests/unit/application/ci/test_track_ci_task.py` | `0` | `All checks passed!` |
| Ruff format | `ruff format --check <same 12 files>` | `0` | `12 files already formatted` |
| Scoped unit + architecture pytest | `PYTHONPATH=src python -m pytest tests/unit/application/ci/test_track_ci_task.py tests/test_pg_migrations.py tests/test_pg_connection.py tests/test_pg_dispatch_ledger.py tests/test_pg_dispatch_adapter.py tests/test_pg_ci_state.py tests/test_architecture_boundary.py -q` | `0` | `95 passed, 59 skipped in 10.62s` (59 skipped require disposable `PG_TEST_DSN`) |

## Scope & Self-Review Checklist
- **Strict Scope Envelope:** PASS — all 13 changed/added paths are within the original Authorized Write Paths plus the approved narrow scope amendments (`session_factory.py`, `tests/test_pg_connection.py`, `tests/unit/application/ci/test_track_ci_task.py`).
- **Migration & Schema Readiness:** PASS — `pg02g_partial_dispatch_replay` sets `down_revision = "pg02f_task_backlog"`, replaces both unconditional `UniqueConstraint`s with partial unique indexes (`status <> 'ACKNOWLEDGED'`), implements reversible `downgrade()`, mirrors definitions in `AgentDispatch.__table_args__`, and updates `EXPECTED_REVISION`.
- **Fail-Closed Replay & CI Tracking Invariants:** PASS — `claim()` still blocks on `ACTIVE`/`BLOCKED`/`DONE` and any `ACKNOWLEDGED` row with `result_sha IS NOT NULL` or an `AgentExecutionEvidence` row, and preserves identity-binding checks across `history`. `needs_binding()` still fails closed on mismatched `pr_number`, non-`READY_IN_REVIEW` status, mismatched `current_head_sha`, or mismatched `repository`.
- **Limitations / Pending:** Live PostgreSQL 16 tests (`PG_TEST_DSN`) are NOT VERIFIED locally and must be verified via hosted `pull_request` CI on the Draft PR.
