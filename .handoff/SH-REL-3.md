# SH-REL-3 handoff

## Changes

- Added optional `TaskBacklogRecord.current_head_sha`, populated it from the ORM task, and made `resume_code` fail closed without a prior head with guidance to use `reopen_blocked_task`.
- Raised local test retries from 2 to 4 and updated retry prompt and exhaustion coverage; the same-error early stop remains unchanged.
- Updated task detail recommendations to offer reopening for pre-publish retry exhaustion and fallback errors when there is no prior head. The Smart Resume selector omits `resume_code` without a prior head.
- Added resume tests for both missing and present prior heads.

## Verification

- `pytest tests/unit/application/dispatch/test_auto_resolve_base_sha.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/application/task/test_create_task.py tests/unit/application/task/test_get_task.py tests/unit/application/task/test_list_tasks.py tests/unit/application/task/test_reopen_blocked_task.py tests/unit/application/task/test_resume_task.py tests/unit/application/task/test_update_task.py tests/unit/application/test_suggest_write_paths.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/web_api/test_web_api.py` — NOT VERIFIED; `pytest` is not installed in the worker container (`pytest: not found`).
- `ruff check` and `ruff format --check` on changed Python modules/tests — NOT VERIFIED; `ruff` is not installed in the worker container (`ruff: not found`).
- `npm run typecheck` in `frontend/` — NOT VERIFIED; frontend dependencies are absent (`tsc: not found`).

No tests or lint checks passed in this container; the Controller should perform the scoped verification.

---
## Controller Verification
- Worker handoff SHA: da7263410102dc982607e5ef5af23322bd76af3f
- Branch: task/SH-REL-3
- Tests: python -m pytest -q -- tests/integration/postgres/test_ci_main_head_promotion_live.py tests/integration/postgres/test_dynamic_config_live.py tests/integration/postgres/test_pg_ci_state.py tests/integration/postgres/test_pg_worker_wiring.py tests/policy/test_architecture_boundary.py tests/policy/test_prompt_instruction_injection.py tests/unit/application/dispatch/test_auto_resolve_base_sha.py tests/unit/application/runtime/test_agent_execution.py tests/unit/application/runtime/test_corrective_comment.py tests/unit/application/runtime/test_handoff_only_escalation.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/application/runtime/test_phase_telemetry.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/application/runtime/test_transient_retry.py tests/unit/application/task/test_create_task.py tests/unit/application/task/test_get_task.py tests/unit/application/task/test_list_tasks.py tests/unit/application/task/test_reopen_blocked_task.py tests/unit/application/task/test_resume_task.py tests/unit/application/task/test_update_task.py tests/unit/application/test_agent_runtime.py tests/unit/application/test_dispatch_runtime_handoff_enhancements.py tests/unit/application/test_suggest_write_paths.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/test_context_compiler.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/web_api/test_web_api.py: exit 0 in credential-free network-disabled test container
