# SH-SCHEMA-1

Implemented within the authorized paths; no migrations or protected files changed.

Changed files:
- `src/agent_workflow/domain/task/backlog.py`: frozen 15-field `TaskMetadata`, strict JSON shape/types, duplicate/extra/missing key rejection, shared phase-key pattern, and canonical encode/decode helpers. Legacy optional fields default safely; read projections retain title-only fixture compatibility and validate every supplied field.
- `src/agent_workflow/infrastructure/database/repositories/task_backlog_repository.py`: canonical encoding/decoding and resume writes; persistence errors retain the existing error mapping and column ownership.
- `src/agent_workflow/infrastructure/database/readers/task_backlog_reader.py`: one canonical parser for summary/details, also reused by the snapshot reader.
- `src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py`: validate metadata with the shared helper while claiming and consuming retry intent. This baseline has no separate phase-assignment write in this module; all supplied assignments now receive canonical validation here.
- `src/agent_workflow/interfaces/mcp/task_request.py` and `tools.py`: constrained phase assignment keys/values and explicit JSON Schema `propertyNames.pattern` for create/update/resume, including whitespace rejection and a 16-entry limit.
- `tests/unit/domain/task/test_task_metadata_schema.py`: exact field set, all-field wrong-type matrix, required/legacy fields, repository/read projection round trips, corrupt JSON/duplicates/assignments, retry marker compatibility, and rejection before resume writes.
- `tests/unit/interfaces/test_mcp_task_backlog.py`: published tool-schema validation with malformed/quoted/whitespace keys; isolated sandbox-state fixture for existing tests.
- `tests/integration/postgres/test_pg_dispatch_ledger.py`: this file contains offline SQLite unit tests, not live PostgreSQL tests. Updated minimal task fixtures and added corruption/rollback checks.

Compatibility detail: existing retry-publish behavior stores a one-shot `resume_mode` alongside task metadata. The canonical schema itself has exactly 15 keys and rejects this key. Dedicated storage helpers explicitly recognize only `resume_mode="retry_publish"`, reject every other extra key, and preserve consumption semantics. Removing this existing runtime marker would require a separate persistence/contract change.

Verification (working files based on supplied base `d854a2ad2415c965b7fc6a38dcd8c0b996d0374b`; no `.git`, exact final HEAD unavailable):
- Scoped command: `/opt/testenv/bin/python -m pytest -q tests/unit/domain/task/test_task_metadata_schema.py tests/unit/interfaces/test_mcp_task_backlog.py tests/integration/postgres/test_pg_dispatch_ledger.py` — 94 passed, 1 failed. The sole failure was a filesystem race while temporary editable-install artifacts were removed during the existing repository traversal test; cleanup is complete. Targeted rerun recorded below.
- PASS: `/opt/testenv/bin/python -m pytest -xq tests/unit/interfaces/test_mcp_task_backlog.py -k 'require_auth_and_dispatch or schema_exposes'` — 4 passed, 30 deselected.
- PASS: `/opt/testenv/bin/ruff check <all 9 changed Python files>` — all checks passed.
- PASS: `/opt/testenv/bin/ruff format --check <all 9 changed Python files>` — 9 files already formatted. File lists are the nine Python paths enumerated above.
- Initial attempts: temporary `/tmp` venv could not load executable dependencies on the noexec mount; switched to preinstalled `/opt/testenv`. An earlier interrupted run encountered sandbox-state validation errors; the isolated test fixture fixes those. No production validation was weakened.
- NOT VERIFIED: live PostgreSQL/Docker e2e, repository-wide tests, remote CI, final commit SHA. Controller owns those checks and publication. No commit, push, PR, external/workflow DB, or Docker access performed.
- PASS: `/opt/testenv/bin/python -m pytest -q tests/unit/interfaces/test_mcp_task_backlog.py::test_orm_backlog_lifecycle_ordering_filters_and_dependencies_met` — 1 passed in 28.09s. Together with the scoped run's 94 passes, all 95 selected tests have passing evidence; no skips.

Exact Ruff commands (both passed):
```sh
/opt/testenv/bin/ruff check src/agent_workflow/domain/task/backlog.py src/agent_workflow/infrastructure/database/readers/task_backlog_reader.py src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py src/agent_workflow/infrastructure/database/repositories/task_backlog_repository.py src/agent_workflow/interfaces/mcp/task_request.py src/agent_workflow/interfaces/mcp/tools.py tests/unit/domain/task/test_task_metadata_schema.py tests/unit/interfaces/test_mcp_task_backlog.py tests/integration/postgres/test_pg_dispatch_ledger.py
/opt/testenv/bin/ruff format --check src/agent_workflow/domain/task/backlog.py src/agent_workflow/infrastructure/database/readers/task_backlog_reader.py src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py src/agent_workflow/infrastructure/database/repositories/task_backlog_repository.py src/agent_workflow/interfaces/mcp/task_request.py src/agent_workflow/interfaces/mcp/tools.py tests/unit/domain/task/test_task_metadata_schema.py tests/unit/interfaces/test_mcp_task_backlog.py tests/integration/postgres/test_pg_dispatch_ledger.py
```

---
## Controller Verification
- Worker handoff SHA: d854a2ad2415c965b7fc6a38dcd8c0b996d0374b
- Branch: task/SH-SCHEMA-1
- Tests: python -m pytest -q -- tests/integration/postgres/test_pg_ci_state.py tests/integration/postgres/test_pg_controller_composition.py tests/integration/postgres/test_pg_dispatch_adapter.py tests/integration/postgres/test_pg_dispatch_ledger.py tests/unit/application/dispatch/test_auto_resolve_base_sha.py tests/unit/application/task/test_create_task.py tests/unit/application/task/test_get_task.py tests/unit/application/task/test_list_tasks.py tests/unit/application/task/test_reopen_blocked_task.py tests/unit/application/task/test_resume_task.py tests/unit/application/task/test_update_task.py tests/unit/application/test_suggest_write_paths.py tests/unit/contracts/test_error_codes.py tests/unit/domain/task/test_task_backlog.py tests/unit/domain/task/test_task_metadata_schema.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/runtime/test_dynamic_dispatch_resolution.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/test_mcp_techlead_integrations.py tests/unit/interfaces/web_api/test_web_api.py: exit 0 in credential-free network-disabled test container
