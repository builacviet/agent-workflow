# SH-OPT-4 handoff

## Changes

- Kept the `write_path_suggester.py` / `backlog_dtos.py` split (`suggested_missing_source_paths` / `suggested_missing_test_paths` + test path ranking) while preserving `suggested_missing_paths` compatibility.
- Fixed `CreateTaskUseCase.execute` (`src/agent_workflow/application/task/use_cases/create_task.py`) and `UpdateTaskUseCase.execute` (`src/agent_workflow/application/task/use_cases/update_task.py`) by replacing unconditional `base_sha = None` clearing with fail-closed validation: raises `BusinessRuleError("base_sha must be null while dependencies are not merged")` only when `depends_on` is non-empty, `not dependencies_met`, and `base_sha is not None`.
- Preserved caller-supplied `base_sha` when `dependencies_met` is `True` so authorized tasks transition to `READY` normally.
- Updated unit tests in `tests/unit/application/task/test_create_task.py` and `tests/unit/application/task/test_update_task.py` to verify unmerged dependency rejection and merged dependency `base_sha` preservation; left `tests/test_mcp_task_backlog.py` and `tests/test_mcp_reopen_blocked_task.py` untouched.

## Verification

- `ruff check` and `ruff format --check` on all 7 modified Python files: PASS (`All checks passed!`, `7 files already formatted`).
- `PYTHONPATH=src python -m agent_workflow.interfaces.cli.verify_fast --root . --tests tests/unit/test_suggest_write_paths.py tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py`: PASS (`122 passed in 84.16s` across 4 test files including `tests/test_architecture_boundary.py`).
- `PYTHONPATH=src python -m pytest tests/test_mcp_task_backlog.py tests/test_mcp_reopen_blocked_task.py -v`: PASS (`7 passed in 48.66s`).
- Note: Running all 5 test files together inside `verify_fast` hit `verify_fast`'s 120s internal subprocess timeout (`119.84s` standalone), so the 2 MCP integration test files were verified in a separate `pytest` run. Full `pytest` and PostgreSQL 16 suites run in hosted `pull_request` CI.
