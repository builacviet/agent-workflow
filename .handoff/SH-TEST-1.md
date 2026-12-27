# SH-TEST-1 — Handoff

- **Task:** `SH-TEST-1`
- **Repository:** `builacviet/agent-workflow`
- **Branch:** `codex/sh-test-1`
- **Base SHA:** `d9980f59f65134aeb8a776540507c835c749dc82` (`d9980f5`)

## Summary of Changes

1. Reorganized all 70 flat Python modules/tests at `tests/` root into `tests/unit/`, `tests/integration/postgres/`, `tests/e2e/`, `tests/policy/`, and `tests/fixtures/` via `git mv`, leaving only `tests/conftest.py` at `tests/` root.
2. Added `tests/policy/test_test_layout.py` to enforce that `tests/` root only contains `conftest.py`.
3. Updated `tests/conftest.py` (`sys.path` repo root) and cross-test imports / `Path(__file__).resolve().parents[...]` / `fixtures` paths in moved tests.
4. Updated moved test paths in:
   - `.github/workflows/v1-ci.yml`
   - `scripts/verify_local.py`
   - `src/agent_workflow/application/runtime/isolated_test.py`
   - `src/agent_workflow/application/runtime/services/agent_execution.py`
   - `src/agent_workflow/application/task/write_path_suggester.py`

## Collected Test Counts (`pytest --collect-only -q`)

- **Before reorganization (base `d9980f5`):** `3098 tests collected in 13.44s` (exit `0`)
- **After reorganization:** `3099 tests collected in 7.57s` (exit `0`; +1 new test `tests/policy/test_test_layout.py::test_tests_root_only_contains_conftest`)

## Verification Commands & Results

| Command | Result | Notes |
| --- | --- | --- |
| `python -m pytest --collect-only -q` | PASS (`exit 0`) | `3099 tests collected in 7.57s` |
| `python -m pytest -q tests/policy` | PASS (`exit 0`) | `232 passed, 1 skipped in 13.66s` |
| `python -m pytest -q tests/unit/test_suggest_write_paths.py tests/unit/test_isolated_test.py tests/unit/test_sh04b1_enhancements.py tests/unit/test_verify_fast.py tests/unit/test_mcp_workflow_tools.py tests/unit/test_agent_workflow_packaging.py tests/unit/test_ci_gate_policy.py` | PASS (`exit 0`) | `94 passed in 7.65s` |
| `python -m compileall -q src tests alembic` | PASS (`exit 0`) | Clean bytecode compilation |
| `python -m ruff check <changed .py>` | PASS (`exit 0`) | `All checks passed!` |
| `python -m ruff format --check <changed .py>` | PASS (`exit 0`) | `43 files already formatted` |
| Full `pytest`, PG16 migrations/integration, Compose smoke | NOT VERIFIED locally | Runs in hosted `pull_request` CI |

## Old -> New Path Mapping

### Added
- `(new)` -> `tests/policy/test_test_layout.py`

### `tests/fixtures/`
- `tests/pg_task_fixtures.py` -> `tests/fixtures/pg_task_fixtures.py`

### `tests/policy/`
- `tests/test_architecture_boundary.py` -> `tests/policy/test_architecture_boundary.py`
- `tests/test_architecture_policy.py` -> `tests/policy/test_architecture_policy.py`
- `tests/test_prompt_instruction_injection.py` -> `tests/policy/test_prompt_instruction_injection.py`
- `tests/test_trusted_git_boundary.py` -> `tests/policy/test_trusted_git_boundary.py`

### `tests/e2e/`
- `tests/live_phase31_smoke.py` -> `tests/e2e/live_phase31_smoke.py`
- `tests/test_pg_controller_once_e2e.py` -> `tests/e2e/test_pg_controller_once_e2e.py`
- `tests/test_pg_dev_compose.py` -> `tests/e2e/test_pg_dev_compose.py`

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

### `tests/unit/`
- `tests/test_agent_runtime.py` -> `tests/unit/test_agent_runtime.py`
- `tests/test_agent_runtime_contract.py` -> `tests/unit/test_agent_runtime_contract.py`
- `tests/test_agent_runtime_wire.py` -> `tests/unit/test_agent_runtime_wire.py`
- `tests/test_agent_runtime_worker.py` -> `tests/unit/test_agent_runtime_worker.py`
- `tests/test_agent_workflow.py` -> `tests/unit/test_agent_workflow.py`
- `tests/test_agent_workflow_packaging.py` -> `tests/unit/test_agent_workflow_packaging.py`
- `tests/test_agy_executor.py` -> `tests/unit/test_agy_executor.py`
- `tests/test_agy_plugin.py` -> `tests/unit/test_agy_plugin.py`
- `tests/test_auth0_oauth.py` -> `tests/unit/test_auth0_oauth.py`
- `tests/test_ci_gate.py` -> `tests/unit/test_ci_gate.py`
- `tests/test_ci_gate_policy.py` -> `tests/unit/test_ci_gate_policy.py`
- `tests/test_ci_only_controller.py` -> `tests/unit/test_ci_only_controller.py`
- `tests/test_ci_ruff_changed.py` -> `tests/unit/test_ci_ruff_changed.py`
- `tests/test_codex_executor.py` -> `tests/unit/test_codex_executor.py`
- `tests/test_context_compiler.py` -> `tests/unit/test_context_compiler.py`
- `tests/test_controller_watch_loop.py` -> `tests/unit/test_controller_watch_loop.py`
- `tests/test_controller_yaml_config.py` -> `tests/unit/test_controller_yaml_config.py`
- `tests/test_device_auth.py` -> `tests/unit/test_device_auth.py`
- `tests/test_domain_states.py` -> `tests/unit/test_domain_states.py`
- `tests/test_gemini_executor.py` -> `tests/unit/test_gemini_executor.py`
- `tests/test_gemini_plugin.py` -> `tests/unit/test_gemini_plugin.py`
- `tests/test_github_app_checks.py` -> `tests/unit/test_github_app_checks.py`
- `tests/test_github_webhook.py` -> `tests/unit/test_github_webhook.py`
- `tests/test_http_deadline.py` -> `tests/unit/test_http_deadline.py`
- `tests/test_isolated_test.py` -> `tests/unit/test_isolated_test.py`
- `tests/test_mcp_reopen_blocked_task.py` -> `tests/unit/test_mcp_reopen_blocked_task.py`
- `tests/test_mcp_task_backlog.py` -> `tests/unit/test_mcp_task_backlog.py`
- `tests/test_mcp_techlead_integrations.py` -> `tests/unit/test_mcp_techlead_integrations.py`
- `tests/test_mcp_workflow_tools.py` -> `tests/unit/test_mcp_workflow_tools.py`
- `tests/test_observability_compose.py` -> `tests/unit/test_observability_compose.py`
- `tests/test_r1_04_publish_uncertainty.py` -> `tests/unit/test_r1_04_publish_uncertainty.py`
- `tests/test_review_bundle_builder.py` -> `tests/unit/test_review_bundle_builder.py`
- `tests/test_runtime_budget.py` -> `tests/unit/test_runtime_budget.py`
- `tests/test_runtime_config_templates.py` -> `tests/unit/test_runtime_config_templates.py`
- `tests/test_runtime_plugins.py` -> `tests/unit/test_runtime_plugins.py`
- `tests/test_sh04b1_enhancements.py` -> `tests/unit/test_sh04b1_enhancements.py`
- `tests/test_tl_reviewer_runtime.py` -> `tests/unit/test_tl_reviewer_runtime.py`
- `tests/test_trusted_git_adapters.py` -> `tests/unit/test_trusted_git_adapters.py`
- `tests/test_trusted_git_app_auth.py` -> `tests/unit/test_trusted_git_app_auth.py`
- `tests/test_trusted_git_cache.py` -> `tests/unit/test_trusted_git_cache.py`
- `tests/test_trusted_git_prepare.py` -> `tests/unit/test_trusted_git_prepare.py`
- `tests/test_trusted_git_repository.py` -> `tests/unit/test_trusted_git_repository.py`
- `tests/test_universal_sandbox.py` -> `tests/unit/test_universal_sandbox.py`
- `tests/test_verify_fast.py` -> `tests/unit/test_verify_fast.py`
- `tests/test_verify_local.py` -> `tests/unit/test_verify_local.py`
- `tests/test_webhook_http.py` -> `tests/unit/test_webhook_http.py`
- `tests/test_worker_config.py` -> `tests/unit/test_worker_config.py`
- `tests/test_worker_images.py` -> `tests/unit/test_worker_images.py`
- `tests/test_worktree_handoff.py` -> `tests/unit/test_worktree_handoff.py`
