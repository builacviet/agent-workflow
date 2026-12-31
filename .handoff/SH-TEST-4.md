# SH-TEST-4 handoff

## Changes

- Added `matches_stem_boundary` to the Application isolated test module and reused it in runtime changed-test mapping and AST context compilation.
- Replaced loose substring stem matching in the context compiler, preserving import-based caller and mapped-test discovery.
- Restricted bare filename suggestions so Python modules under `src/` are matched through qualified paths, reverse imports, and patch targets. Bare names remain available for explicit non-source Python targets and non-Python targets.
- Added focused compiler and write-path suggestion coverage, including substring false positives and retained AST mappings.

## Acceptance criteria

- Boundary stem matcher shared by both callers: PASS by implementation.
- Bare `src/*.py` basename suppression with qualified path and AST reference support: PASS by implementation.
- Focused tests added, including scoped test-selection coverage requested to remain green: NOT VERIFIED in this retry.
- No database migrations or protected-path edits: PASS (none made).
- Ruff and required `pull_request` CI on exact PR HEAD: NOT VERIFIED (Controller-owned CI; Ruff unavailable in this container).

## Verification

- Earlier Controller pre-publish run — FAIL (362 passed, 1 skipped, 1 failed): a legacy assertion expected `tests/test_other_engine.py` to match `engine` as a substring. The assertion was updated to enforce boundary behavior; import-based `tests/unit/test_engine_flow.py` mapping remains asserted.
- Retry 2/4 — FAIL before usable test evidence: sanitized failure summary was `invalid scoped test request` for `tests/unit/infrastructure/test_context_compiler.py::test_ast_compiler_extracts_symbols_callers_tests_and_stages_atomically`. This message is emitted by the scoped test launcher; no source assertion or traceback was provided, so the code-level cause is NOT VERIFIED.
- Worker `pytest -q tests/unit/infrastructure/test_context_compiler.py::test_ast_compiler_extracts_symbols_callers_tests_and_stages_atomically` — NOT RUN: `pytest` executable is not installed (`/bin/sh: pytest: not found`). `python3 -m pytest -q ...` — NOT RUN: Python has no `pytest` module. Controller scoped launch also returned `invalid scoped test request` without test output.
- `ruff check ... && ruff format --check ...` on changed Python files — NOT RUN: `ruff` executable is not installed (`/bin/sh: ruff: not found`).
- `python3 -m compileall -q` on changed Python files — PASS.

Controller should run the requested scoped tests and Ruff checks in its verification environment.

---
## Controller Verification
- Worker handoff SHA: c30004f81b47b41c1a21050b03a301ecf61bcd16
- Branch: task/SH-TEST-4
- Tests: python -m pytest -q -- tests/integration/postgres/test_pg_worker_wiring.py tests/policy/test_architecture_boundary.py tests/policy/test_prompt_instruction_injection.py tests/unit/application/runtime/test_agent_execution.py tests/unit/application/runtime/test_corrective_comment.py tests/unit/application/runtime/test_handoff_only_escalation.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/application/runtime/test_phase_telemetry.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/application/runtime/test_transient_retry.py tests/unit/application/test_agent_runtime.py tests/unit/application/test_dispatch_runtime_handoff_enhancements.py tests/unit/application/test_isolated_test.py tests/unit/application/test_suggest_write_paths.py tests/unit/domain/test_protected_paths.py tests/unit/infrastructure/test_context_compiler.py tests/unit/infrastructure/test_verify_fast.py tests/unit/interfaces/test_mcp_task_backlog.py: exit 0 in credential-free network-disabled test container
