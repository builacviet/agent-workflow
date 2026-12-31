# Handoff — SH-TEST-3

## Summary of Changes

- `src/agent_workflow/application/runtime/services/agent_execution.py`:
  - In `_select_scoped_test_targets()`, only add explicit test files from `write_paths` and `context_paths` when `changed_paths` + `mapped_test_paths` + AST/stem mapping resolved zero direct test targets (`if not targets:`), instead of unconditionally pulling in every transitive `auto_added_test_path`.
  - Preserves existing `_is_excluded_container_test` exclusions (`tests/e2e/`, `*_live.py`, `*_e2e.py`, sandbox tmpfs tests), keeping `test_pg_migrations.py` eligible when explicitly changed in the diff.
- `docs/roles/worker-dev.md` (Owner HIGH approved):
  - Updated `Scoped verification` line so `dev.code` runs only test files created or modified in the current round (skipping `pytest` for docs/handoff-only edits), leaving broader diff-scoped tests to the Host Controller `test` phase and full suite/PG integration to GitHub CI.
- `tests/unit/application/runtime/test_scoped_test_selection.py`:
  - Added regression tests covering diff-first selection skipping unrelated explicit `write_paths`/`context_paths` tests, and fallback to `write_paths`/`context_paths` when a diff resolves zero direct tests.

## Notes

- Zero DB migrations.
- `SH-TEST-2A/2B` guarantees (`fast_retry` -> `full_confirm`, strict node ID validation, compact retry prompt) are unchanged.
