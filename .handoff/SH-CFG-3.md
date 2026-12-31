# SH-CFG-3 handoff

## Changes

- Added PostgreSQL routing_matrix ORM mapping and Alembic migration pg02p_data_driven_routing_matrix.py, with seeded backend-py dev/reviewer preferences for fast, standard, and strict tiers. Downgrade drops the new table; the revision joins the existing pg02o heads.
- Added routing matrix domain DTO/validation and database reader support. Dynamic config snapshots now include persisted matrix rows.
- Replaced hardcoded tier model tuples with matrix-driven selection. Disabled agents are excluded, matrix priority determines fallback order, reviewers prefer another quota bucket and fall back when needed, and strict reviewers must also have a different runtime provider.
- Authorization resolves omitted assignment provider values from persisted agent configuration before strict-tier validation.
- Updated dynamic-config and task-create unit fixtures and selector coverage to supply matrix entries.
- Follow-up failure fixes: restored the established fail-closed messages for missing enabled coder and strict reviewer candidates; updated migration head assertions for pg02p and included RoutingMatrixRow in the canonical mapper registry check.

## Acceptance criteria evidence

- Data-driven persisted routing and tier model preferences: implemented for seeded backend-py routes.
- Disabled-agent fallback and all-disabled failures: selection filters disabled agents before matching and raises BusinessRuleError when no matrix candidate remains.
- Quota bucket preference and strict provider filtering: implemented in matrix candidate selection.
- Missing provider resolution: implemented in snapshot_authorized_phase_assignments.
- Migration upgrade/downgrade: migration authored; live PostgreSQL verification not run in this container.

## Verification

- python3 -m compileall -q on changed Python files: PASS.
- python3 -m pytest tests/unit/infrastructure/runtime/test_dynamic_config.py -q: NOT VERIFIED; pytest is not installed (No module named pytest).
- pytest -q tests/unit/application/task/test_create_task.py tests/unit/infrastructure/database/test_postgres_import_compatibility.py tests/unit/infrastructure/runtime/test_dynamic_config.py: NOT VERIFIED; pytest executable is not installed in this retry container.
- Ruff check/format: NOT VERIFIED; neither ruff nor uv is installed.
- Live PostgreSQL migration and integration tests: NOT VERIFIED; no PostgreSQL test DSN/tools available.
- Controller retry report: `invalid scoped test request`. The five reported node IDs pass the worker CLI's `_is_valid_test_target` validator when checked directly, including both `[agentsN]` parametrizations; this does not reproduce the reported request failure.
- Retry verification: attempted `pytest -q` and `python3 -m pytest -q` for the reported migration, task authorization, strict reviewer, and canonical mapping tests. Both were unavailable because pytest is not installed (`pytest: not found` / `No module named pytest`). No test result can be inferred from this container.
- Integration migration checks still pin `EXPECTED_REVISION` to pg02o. `session_factory.py` is outside this task's allowed_write_paths; this task did not change that runtime contract.

## CI migration repair

- Updated `tests/integration/postgres/test_pg_migrations.py` so its public-schema table inventory includes the `routing_matrix` table created by the new head migration. This resolves the baseline inventory assertion against an upgraded database.
- `python3 -m compileall -q tests/integration/postgres/test_pg_migrations.py`: PASS.
- Scoped unit and migration pytest command: NOT VERIFIED; `python3 -m pytest` reports `No module named pytest` in this worker.
- Ruff check/format: NOT VERIFIED; Ruff and uv are unavailable in this worker.
- Live PostgreSQL migration checks: NOT VERIFIED; worker has no test DSN or PostgreSQL tooling.
- Scope limitation found during repair: `session_factory.py` still pins runtime readiness to `pg02o_dispatch_error_code`, while Alembic head is now `pg02p_data_driven_routing_matrix`. Updating that runtime pin is outside `allowed_write_paths`; the Controller should amend scope before treating the migration as runtime-ready.

---
## Controller Verification
- Worker handoff SHA: 9d624f6c0e0fd07cc658d1db1fda90a703859a48
- Branch: task/SH-CFG-3
- Tests: python -m pytest -q -- tests/integration/postgres/test_get_review_context.py tests/integration/postgres/test_pg_ci_auto_repair.py tests/integration/postgres/test_pg_ci_state.py tests/integration/postgres/test_pg_dispatch_ledger.py tests/integration/postgres/test_pg_migrations.py tests/integration/postgres/test_pg_worker_wiring.py tests/integration/postgres/test_pg_workflow_adapter.py tests/policy/test_architecture_boundary.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py tests/unit/application/test_agent_runtime_wire.py tests/unit/application/test_review_bundle_builder.py tests/unit/application/test_suggest_write_paths.py tests/unit/contracts/test_error_codes.py tests/unit/domain/test_protected_paths.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/database/test_postgres_import_compatibility.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/test_agy_plugin.py tests/unit/infrastructure/test_device_auth.py tests/unit/infrastructure/test_runtime_plugins.py tests/unit/infrastructure/test_worker_images.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/web_api/test_web_api.py: exit 0 in credential-free network-disabled test container

---
## Controller Verification
- Worker handoff SHA: 8fb0a750e5ac894004ed3bcf3621bf269d392ab5
- Branch: task/SH-CFG-3
- Tests: python -m pytest -q -- tests/integration/postgres/test_get_review_context.py tests/integration/postgres/test_pg_ci_auto_repair.py tests/integration/postgres/test_pg_ci_state.py tests/integration/postgres/test_pg_dispatch_ledger.py tests/integration/postgres/test_pg_migrations.py tests/integration/postgres/test_pg_worker_wiring.py tests/integration/postgres/test_pg_workflow_adapter.py tests/policy/test_architecture_boundary.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/application/task/test_create_task.py tests/unit/application/test_agent_runtime_wire.py tests/unit/application/test_review_bundle_builder.py tests/unit/application/test_suggest_write_paths.py tests/unit/contracts/test_error_codes.py tests/unit/domain/test_protected_paths.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/database/test_postgres_import_compatibility.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/test_agy_plugin.py tests/unit/infrastructure/test_device_auth.py tests/unit/infrastructure/test_runtime_plugins.py tests/unit/infrastructure/test_worker_images.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/web_api/test_web_api.py: exit 0 in credential-free network-disabled test container
