# SH-SCOPE-1 Handoff

## Changes

- `src/agent_workflow/domain/task/backlog.py`: allow literal bounded directory/module prefixes in `allowed_write_paths`; reject wildcard patterns and broad top-level directory scopes. Existing application checks still apply the protected-path deny-list unless the explicit allow flag is true.
- `src/agent_workflow/application/task/write_path_suggester.py`: report affected composition dependency modules, server entrypoints, and repository files as `suggested_wiring_paths`, separate from read-only source context.
- `src/agent_workflow/infrastructure/runtime/verify_fast.py`: select tests only from changed test files and source files mapped from the changed-file diff. Explicit test targets narrow that selection; architecture tests are no longer added unconditionally.
- Added unit coverage for bounded prefixes, protected-prefix denial, wiring hints, and diff-based test selection.
- Updated the trailing-slash/deduplication test to use the bounded `tests/unit` prefix, and aligned the verify-fast failure fixture with the diff-derived source-to-test mapping (`extra.py` -> `test_extra_*.py`).

## Acceptance criteria

- Bounded literal prefix acceptance and broad/wildcard rejection: implemented.
- Protected path checks remain enforced by create/update/resume application use cases, including a protected directory prefix: covered by task creation test.
- Wiring candidates separated from read-only context paths: implemented and covered.
- Test selection derives from changed files and mapped source tests, avoiding unrelated explicit targets: implemented and covered.

## Verification

- `python3 -m py_compile` on all three source modules and all eight authorized unit test modules: PASS.
- `python3 -m ruff check` on the changed Python files: NOT VERIFIED; Ruff is not installed (`No module named ruff`).
- Required eight-file scoped pytest command (`PYTHONPATH=src python3 -m pytest -q ...`): NOT VERIFIED; pytest is not installed (`No module named pytest`).
- `python3 -m pip --version`: NOT AVAILABLE (`No module named pip`), so dependencies could not be installed in this worker.
- Hosted Controller verification and pull_request CI remain required.
