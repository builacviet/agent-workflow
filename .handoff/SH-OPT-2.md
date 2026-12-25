# SH-OPT-2 handoff

## Changes

- Moved AST reverse import, patch/setattr reference, direct path reference, and protected path detection into `src/agent_workflow/application/task/write_path_suggester.py`; removed the standalone script.
- Integrated non-blocking `suggested_missing_paths` and `protected_paths_warning` into shared create/update `TaskSummary` results, surfaced by MCP and Web Admin serializers.
- Updated suggestion tests to import the Application module and added create/update use case coverage for suggestions and protected path warnings.

## Acceptance criteria

- AC 1: implemented.
- AC 2: implemented for the shared Application use cases and both response serializers.
- AC 3: implemented.
- AC 4: NOT VERIFIED here; Controller owns `verify_fast` and CI on the exact PR HEAD.

## Verification

- Retry fix: `UpdateTaskUseCase` now includes the task's prior `allowed_write_paths` as analysis references, so reverse-import suggestions remain visible when an update replaces those paths. Missing-path comparison still uses the updated write/context paths.
- `pytest -q tests/unit/application/task/test_update_task.py` — NOT VERIFIED; `pytest` is not installed in this worker container (exit 127).
- Ruff lint/format on changed Python files — NOT VERIFIED; `ruff` is not installed in this worker container.
- `python3 -m compileall -q src/agent_workflow/application/task/write_path_suggester.py src/agent_workflow/application/task/use_cases/update_task.py tests/unit/application/task/test_update_task.py` — PASS.
- Controller pre-publish suite before retry — FAIL: 1 failed, 290 passed, 40 skipped; failure was `test_update_returns_write_path_suggestions_and_protected_warning`. Re-run by Controller required.

---
## Controller Verification
- Worker handoff SHA: b38dc87d4be496d478222a93a4854d64446ecb03
- Branch: task/SH-OPT-2
- Tests: python -m pytest -q -- tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py tests/unit/test_suggest_write_paths.py: exit 0 in credential-free network-disabled test container
