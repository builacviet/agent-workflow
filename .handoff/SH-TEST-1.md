# SH-TEST-1 — Handoff

- **Task:** `SH-TEST-1`
- **Repository:** `builacviet/agent-workflow`
- **Branch:** `codex/sh-test-1`
- **Base SHA:** `d9980f59f65134aeb8a776540507c835c749dc82` (`d9980f5`)

## Summary of Changes

1. Reorganized all flat Python modules/tests at `tests/` root and `tests/unit/` root via `git mv` into `tests/unit/<layer>/` (`domain/`, `contracts/`, `application/`, `infrastructure/`, `interfaces/`, `workers/`, `scripts/`), `tests/integration/postgres/`, `tests/integration/compose/`, `tests/e2e/`, `tests/policy/`, and `tests/fixtures/`, keeping only `tests/conftest.py` at `tests/` root.
2. Renamed task-ID test filenames to behavior/module-based names:
   - `tests/test_sh04b1_enhancements.py` -> `tests/unit/application/test_dispatch_runtime_handoff_enhancements.py`
   - `tests/test_r1_04_publish_uncertainty.py` -> `tests/unit/workers/test_trusted_git_publish_uncertainty.py`
3. Added `tests/policy/test_test_layout.py` enforcing all 4 layout rules:
   - `tests/` root only contains `conftest.py`.
   - Top-level directories under `tests/` are bounded to `{policy, unit, integration, e2e, fixtures}`.
   - No flat `test_*.py` directly under `tests/unit/` and only valid layer subdirectories.
   - No task-ID test filenames (`test_sh*`, `test_r1_*`).
4. Updated `tests/conftest.py`, moved test `parents[...]` / `fixtures` / cross-test imports, and updated path references in:
   - `.github/workflows/v1-ci.yml` (runs `tests/policy`, collapsed `tests/integration/postgres`, and `tests/integration/compose/test_pg_dev_compose.py`)
   - `scripts/verify_local.py` (collapsed `PG_TESTS = ("tests/integration/postgres",)` and `("tests/policy",)`)
   - `src/agent_workflow/application/runtime/isolated_test.py`
   - `src/agent_workflow/application/runtime/services/agent_execution.py`
   - `src/agent_workflow/application/task/write_path_suggester.py`

## Collected Test Counts (`pytest --collect-only -q`)

- **Before reorganization (base `d9980f5`):** `3098 tests collected in 13.44s` (exit `0`)
- **After reorganization + Round 1 fixes:** `3102 tests collected in 4.27s` (exit `0`; +4 new tests in `tests/policy/test_test_layout.py`)

## Verification Commands & Results

| Command | Result | Notes |
| --- | --- | --- |
| `python -m pytest --collect-only -q` | PASS (`exit 0`) | `3102 tests collected in 4.27s` |
| `python -m pytest -q tests/policy` | PASS (`exit 0`) | `253 passed, 1 skipped in 13.78s` |
| `python -m pytest -q tests/unit/application/test_suggest_write_paths.py tests/unit/application/test_isolated_test.py tests/unit/application/test_dispatch_runtime_handoff_enhancements.py tests/unit/infrastructure/test_verify_fast.py tests/unit/interfaces/test_mcp_workflow_tools.py tests/unit/scripts/test_agent_workflow_packaging.py tests/unit/workers/test_trusted_git_publish_uncertainty.py tests/integration/compose/test_observability_compose.py` | PASS (`exit 0`) | `144 passed in 8.70s` |
| `python -m compileall -q src tests alembic` | PASS (`exit 0`) | Clean bytecode compilation |
| `python -m ruff check <changed .py>` & `ruff format --check <changed .py>` | PASS (`exit 0`) | `All checks passed!`, `28 files already formatted` |
| Full `pytest`, PG16 migrations/integration, Compose smoke | NOT VERIFIED locally | Runs in hosted `pull_request` CI |

## Final Old -> New Path Mapping (vs Base `d9980f5`)

### Added
- `(new)` -> `tests/policy/test_test_layout.py`

### `tests/fixtures/`
- `tests/pg_task_fixtures.py` -> `tests/fixtures/pg_task_fixtures.py`

### `tests/policy/`
- `tests/test_architecture_boundary.py` -> `tests/policy/test_architecture_boundary.py`
- `tests/test_architecture_policy.py` -> `tests/policy/test_architecture_policy.py`
- `tests/test_ci_gate_policy.py` -> `tests/policy/test_ci_gate_policy.py`
- `tests/test_prompt_instruction_injection.py` -> `tests/policy/test_prompt_instruction_injection.py`
- `tests/test_trusted_git_boundary.py` -> `tests/policy/test_trusted_git_boundary.py`

### `tests/e2e/`
- `tests/live_phase31_smoke.py` -> `tests/e2e/live_phase31_smoke.py`
- `tests/test_pg_controller_once_e2e.py` -> `tests/e2e/test_pg_controller_once_e2e.py`

### `tests/integration/compose/`
- `tests/test_observability_compose.py` -> `tests/integration/compose/test_observability_compose.py`
- `tests/test_pg_dev_compose.py` -> `tests/integration/compose/test_pg_dev_compose.py`

### `tests/integration/postgres/`
- `tests/test_pg_ci_auto_repair.py` -> `tests/integration/postgres/test_pg_ci_auto_repair.py`
- `tests/test_pg_ci_leadership.py` -> `tests/integration/postgres/test_pg_ci_leadership.py`
- `tests/test_pg_ci_state.py` -> `tests/integration/postgres/test_pg_ci_state.py`
- `tests/test_pg_connection.py` -> `tests/integration/postgres/test_pg_connection.py`
- `tests/test_pg_controller_composition.py` -> `tests/integration/postgres/test_pg_controller_composition.py`
- `tests/test_pg_controller_leadership.py` -> `tests/integration/postgres/test_pg_controller_leadership.py`
- `tests/test_pg_dispatch_adapter.py` -> `tests/integration/postgres/test_pg_dispatch_adapter.py`
- `tests/test_pg_dispatch_ledger.py` -> `tests/integration/postgres/test_pg_dispatch_ledger.py`
- `tests/test_pg_leadership.py` -> `tests/integration/postgres/test_pg_leadership.py`
- `tests/test_pg_migrations.py` -> `tests/integration/postgres/test_pg_migrations.py`
- `tests/test_pg_webhook_adapter.py` -> `tests/integration/postgres/test_pg_webhook_adapter.py`
- `tests/test_pg_worker_wiring.py` -> `tests/integration/postgres/test_pg_worker_wiring.py`
- `tests/test_pg_workflow_adapter.py` -> `tests/integration/postgres/test_pg_workflow_adapter.py`

### `tests/unit/domain/`
- `tests/test_domain_states.py` -> `tests/unit/domain/test_domain_states.py`

### `tests/unit/contracts/`
- `tests/test_agent_runtime_contract.py` -> `tests/unit/contracts/test_agent_runtime_contract.py`
- `tests/unit/test_worker_contract_boundary.py` -> `tests/unit/contracts/test_worker_contract_boundary.py`

### `tests/unit/application/`
- `tests/test_agent_runtime.py` -> `tests/unit/application/test_agent_runtime.py`
- `tests/test_agent_runtime_wire.py` -> `tests/unit/application/test_agent_runtime_wire.py`
- `tests/test_ci_gate.py` -> `tests/unit/application/test_ci_gate.py`
- `tests/test_controller_watch_loop.py` -> `tests/unit/application/test_controller_watch_loop.py`
- `tests/unit/test_get_coder_assignment.py` -> `tests/unit/application/test_get_coder_assignment.py`
- `tests/test_isolated_test.py` -> `tests/unit/application/test_isolated_test.py`
- `tests/unit/test_register_task_handoff.py` -> `tests/unit/application/test_register_task_handoff.py`
- `tests/test_review_bundle_builder.py` -> `tests/unit/application/test_review_bundle_builder.py`
- `tests/test_runtime_budget.py` -> `tests/unit/application/test_runtime_budget.py`
- `tests/test_sh04b1_enhancements.py` -> `tests/unit/application/test_dispatch_runtime_handoff_enhancements.py`
- `tests/unit/test_suggest_write_paths.py` -> `tests/unit/application/test_suggest_write_paths.py`
- `tests/test_worktree_handoff.py` -> `tests/unit/application/test_worktree_handoff.py`

### `tests/unit/infrastructure/`
- `tests/test_agent_workflow.py` -> `tests/unit/infrastructure/test_agent_workflow.py`
- `tests/test_agy_executor.py` -> `tests/unit/infrastructure/test_agy_executor.py`
- `tests/test_agy_plugin.py` -> `tests/unit/infrastructure/test_agy_plugin.py`
- `tests/test_auth0_oauth.py` -> `tests/unit/infrastructure/test_auth0_oauth.py`
- `tests/test_codex_executor.py` -> `tests/unit/infrastructure/test_codex_executor.py`
- `tests/test_context_compiler.py` -> `tests/unit/infrastructure/test_context_compiler.py`
- `tests/test_controller_yaml_config.py` -> `tests/unit/infrastructure/test_controller_yaml_config.py`
- `tests/test_device_auth.py` -> `tests/unit/infrastructure/test_device_auth.py`
- `tests/test_gemini_executor.py` -> `tests/unit/infrastructure/test_gemini_executor.py`
- `tests/test_gemini_plugin.py` -> `tests/unit/infrastructure/test_gemini_plugin.py`
- `tests/test_github_app_checks.py` -> `tests/unit/infrastructure/test_github_app_checks.py`
- `tests/test_github_webhook.py` -> `tests/unit/infrastructure/test_github_webhook.py`
- `tests/test_http_deadline.py` -> `tests/unit/infrastructure/test_http_deadline.py`
- `tests/test_runtime_config_templates.py` -> `tests/unit/infrastructure/test_runtime_config_templates.py`
- `tests/test_runtime_plugins.py` -> `tests/unit/infrastructure/test_runtime_plugins.py`
- `tests/test_tl_reviewer_runtime.py` -> `tests/unit/infrastructure/test_tl_reviewer_runtime.py`
- `tests/test_universal_sandbox.py` -> `tests/unit/infrastructure/test_universal_sandbox.py`
- `tests/test_verify_fast.py` -> `tests/unit/infrastructure/test_verify_fast.py`
- `tests/test_worker_config.py` -> `tests/unit/infrastructure/test_worker_config.py`
- `tests/test_worker_images.py` -> `tests/unit/infrastructure/test_worker_images.py`

### `tests/unit/interfaces/`
- `tests/unit/test_agent_runtime_cli.py` -> `tests/unit/interfaces/test_agent_runtime_cli.py`
- `tests/test_ci_only_controller.py` -> `tests/unit/interfaces/test_ci_only_controller.py`
- `tests/test_mcp_reopen_blocked_task.py` -> `tests/unit/interfaces/test_mcp_reopen_blocked_task.py`
- `tests/test_mcp_task_backlog.py` -> `tests/unit/interfaces/test_mcp_task_backlog.py`
- `tests/test_mcp_techlead_integrations.py` -> `tests/unit/interfaces/test_mcp_techlead_integrations.py`
- `tests/test_mcp_workflow_tools.py` -> `tests/unit/interfaces/test_mcp_workflow_tools.py`
- `tests/test_webhook_http.py` -> `tests/unit/interfaces/test_webhook_http.py`

### `tests/unit/workers/`
- `tests/test_agent_runtime_worker.py` -> `tests/unit/workers/test_agent_runtime_worker.py`
- `tests/test_r1_04_publish_uncertainty.py` -> `tests/unit/workers/test_trusted_git_publish_uncertainty.py`
- `tests/test_trusted_git_adapters.py` -> `tests/unit/workers/test_trusted_git_adapters.py`
- `tests/test_trusted_git_app_auth.py` -> `tests/unit/workers/test_trusted_git_app_auth.py`
- `tests/test_trusted_git_cache.py` -> `tests/unit/workers/test_trusted_git_cache.py`
- `tests/test_trusted_git_prepare.py` -> `tests/unit/workers/test_trusted_git_prepare.py`
- `tests/test_trusted_git_repository.py` -> `tests/unit/workers/test_trusted_git_repository.py`

### `tests/unit/scripts/`
- `tests/test_agent_workflow_packaging.py` -> `tests/unit/scripts/test_agent_workflow_packaging.py`
- `tests/test_ci_ruff_changed.py` -> `tests/unit/scripts/test_ci_ruff_changed.py`
- `tests/test_verify_local.py` -> `tests/unit/scripts/test_verify_local.py`
