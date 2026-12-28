# SH-CFG-2 handoff

## Changes

- `src/agent_workflow/application/task/use_cases/create_task.py`: Strict-tier cross-provider correction uses the provider on the coder `PhaseAssignment` and selects an enabled reviewer from `list_agents()`; it does not call a method absent from the reader port.
- `src/agent_workflow/domain/runtime/dynamic_config.py`: when Strict has enabled agents but no cross-provider reviewer candidate, preserve a reviewer selection long enough for the strict cross-provider guard to raise its specific `BusinessRuleError`.
- `tests/unit/application/task/test_create_task.py`: covers explicit coder override reviewer replacement, explicit same-provider reviewer rejection, no cross-provider reviewer rejection, and missing/disabled required coder failure.

## Acceptance coverage

- Addresses review finding F1, including the explicit coder override matching the configured same-provider reviewer.
- Adds F2 coverage for strict cross-provider rejection and missing/disabled required coder agents.

## Verification

- `python3 -m pytest -q -- tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/application/test_suggest_write_paths.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/test_agy_plugin.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/web_api/test_web_api.py`: NOT VERIFIED; `pytest` is unavailable (`No module named pytest`). These are all `tests/unit/...` entries in `allowed_write_paths`.
- `python3 -m ruff check ...` and `python3 -m ruff format --check ...` for changed Python files: NOT VERIFIED; `ruff` is unavailable (`No module named ruff`).
- `python3 -m compileall -q src/agent_workflow/application/task/use_cases/create_task.py src/agent_workflow/domain/runtime/dynamic_config.py tests/unit/application/task/test_create_task.py`: PASS.
- Controller scoped verification remains required. The preceding Controller test failure was the no-cross-provider test receiving `missing enabled default agent for reviewer.review`; the selector now reaches the intended strict cross-provider error.

Controller scoped verification remains required.

---
## Controller Verification
- Worker handoff SHA: 0463195b32bf695e9ffc54a5c46d5b423c1f4ce8
- Branch: task/SH-CFG-2
- Tests: python -m pytest -q -- tests/unit/application/task/test_create_task.py: exit 0 in credential-free network-disabled test container
