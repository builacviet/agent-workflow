# SH-UI-4 — Routing Matrix CRUD API & Editor UI Handoff

## Summary of Changes
- **Repository (`src/agent_workflow/infrastructure/database/repositories/dynamic_config_repository.py`)**:
  - Added `upsert_routing_matrix(self, config: RoutingMatrixConfig, now: float) -> RoutingMatrixConfig` validating strictly via `validate_routing_matrix_config` and upserting into `RoutingMatrixRow` (zero DB migrations).
  - Added `delete_routing_matrix(self, role: str, phase: str, worker_profile: str, task_tier: str, preferred_model: str) -> bool` validating key fields and deleting matching `RoutingMatrixRow`.
- **Web Admin API (`src/agent_workflow/interfaces/web_api/schemas.py`, `app.py`, `src/agent_workflow/composition/web_api_deps.py`)**:
  - Added `UpsertRoutingMatrixRequest`, `DeleteRoutingMatrixRequest`, and `serialize_routing_matrix` in `schemas.py` (failing closed with HTTP 400 on invalid `task_tier`, `priority`, slug fields, `preferred_effort`, or extra fields).
  - Added `upsert_routing_matrix` and `delete_routing_matrix` to `IWebApiBackend` and `PostgresWebApiBackend`.
  - Exposed authenticated routes `GET /api/routing-matrix`, `PUT /api/routing-matrix`, and `DELETE /api/routing-matrix` (supporting JSON body or query parameters).
- **Frontend UI (`frontend/src/types/api.ts`, `frontend/src/components/AgentsRoutingView.tsx`)**:
  - Added `TaskTier`, `EffortLevel`, `RoutingMatrixEntry`, `UpsertRoutingMatrixPayload`, and `DeleteRoutingMatrixPayload` types.
  - Added a compact **Routing Matrix** section in `AgentsRoutingView.tsx` with `Role / Phase`, `Worker Profile`, and `Task Tier` filters, inline edit/save (`preferred_model`, `preferred_effort`, `priority`, `quota_bucket`), delete, and add-entry form, plus the rotation note explaining deterministic `task_id` rotation for tied priorities and lower-priority-first preference.
- **Unit Tests (`tests/unit/interfaces/web_api/test_web_api.py`, `tests/unit/infrastructure/runtime/test_dynamic_config.py`)**:
  - Added `test_routing_matrix_crud_endpoints_happy_path_and_validation` covering auth, `GET`/`PUT`/`DELETE /api/routing-matrix`, 404 on missing delete, and 400 validation errors.
  - Added `test_repository_upsert_and_delete_routing_matrix` covering SQLite-backed insert, update, validation error, and delete.

## Verification
- **Scoped unit tests** (`pytest -q tests/unit/interfaces/web_api tests/unit/application/runtime/test_handoff_only_escalation.py tests/unit/application/test_dispatch_runtime_handoff_enhancements.py tests/unit/interfaces/test_agent_runtime_cli.py tests/unit/workers/test_trusted_git_cache.py tests/unit/workers/test_trusted_git_repository.py tests/unit/application/test_suggest_write_paths.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/application/runtime/test_scoped_test_selection.py`): **124 passed** in 58.91s (`PASS`).
- **Ruff lint & format** (`ruff check ...` and `ruff format --check ...` on all 6 changed Python files): **All checks passed**, 6 files formatted (`PASS`).
- **Frontend `npm run build` (`tsc --noEmit && vite build`)**: `NOT VERIFIED` in isolated worker container (`tsc: not found`, `node_modules` not installed in container); will be verified by Host / `pull_request` CI.
- **PostgreSQL integration tests (`tests/integration/postgres/test_dynamic_config_live.py`)**: `NOT VERIFIED` in isolated worker container (no PostgreSQL service); handled by Host / CI.

## Post-Merge Deployment Note
- After merging to `main`, rebuild and restart `admin-api` and `admin-ui` via `deploy-local.ps1 -Pull`.

---
## Controller Verification
- Worker handoff SHA: 8925fcb4348b7eb456b661679053b0ed7e601703
- Branch: task/SH-UI-4
- Tests: python -m pytest -q -- tests/unit/application/ci/test_check_ci_approval.py tests/unit/application/runtime/test_handoff_only_escalation.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/application/task/test_create_task.py tests/unit/application/test_dispatch_runtime_handoff_enhancements.py tests/unit/application/test_suggest_write_paths.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/test_github_app_checks.py tests/unit/interfaces/test_agent_runtime_cli.py tests/unit/interfaces/web_api/test_web_api.py tests/unit/interfaces/web_api/test_web_api_phases.py tests/unit/workers/test_trusted_git_app_auth.py tests/unit/workers/test_trusted_git_cache.py tests/unit/workers/test_trusted_git_repository.py: exit 0 in credential-free network-disabled test container
