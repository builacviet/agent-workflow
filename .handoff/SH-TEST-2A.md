# SH-TEST-2A — Clean Pytest Failure Output, Compact Retry Prompt & Accurate Scoped Test Selection

## Summary

- **Task:** `SH-TEST-2A`
- **Repository:** `builacviet/agent-workflow`
- **Base SHA:** `f6d75ca2cf78a24edfd4dac08e6a16373e36186b` (`origin/main`)
- **Branch:** `task/SH-TEST-2A`
- **Risk:** LOW (no DB migrations, no protected paths)
- **Actor disclosure:** Published with Owner-connected GitHub CLI account `builacviet` (no bot impersonation).

## Changes

1. **Worker test CLI (`src/agent_workflow/workers/agent_runtime/interfaces/cli.py`):**
   - Updated `_run_scoped_tests` to run pytest with `--tb=short`, `--disable-warnings`, and `--maxfail=10`, preserving the `--` target separator and strict target validation.
2. **Failure summary (`src/agent_workflow/application/runtime/services/test_retry.py`):**
   - Reused `_is_noisy_frame` and `_is_warning_line` from `agent_workflow.application.runtime.isolated_test` inside `_strip_pytest_noise`.
   - Updated `sanitize_test_failure_summary` to strip pytest `warnings summary` sections, warning lines, and noisy `/_pytest/` or `/pluggy/` frames (and their indented source snippet lines) while preserving `FAILED`/`ERROR` lines, `AssertionError` diffs, failing `file:line`, and `short test summary info` within the 6000-char budget.
   - Added `extract_failed_test_nodes` and optional `previous_edited_files` / `repeated_failing_tests` parameters on `build_test_retry_prompt` to emit a concise `Previous attempt summary:` section.
3. **Compact retry prompt & scoped test selection (`src/agent_workflow/application/runtime/services/agent_execution.py`):**
   - On `local_test_retry` rounds, passed `retry_base_prompt` (omitting the stale pre-edit AST `brief_note`, keeping worker instructions and task contract) plus `previous_edited_files=changed_paths` and `repeated_failing_tests` computed from consecutive failing node IDs. Set `bundle_chars = 0` for retry rounds.
   - Added `"_live.py"` to `_EXCLUDED_CONTAINER_TEST_SUBSTRINGS` so live-Postgres tests are excluded from the offline `--network=none` local test container while offline migration tests such as `test_pg_migrations.py` remain included.
   - Added `_matches_stem_boundary` and updated `_map_changed_sources_to_tests` to evaluate AST import matching first (primary) and restrict filename stem matching to `test_<stem>.py` or `test_<stem>_*.py`.
4. **Unit tests:**
   - `tests/unit/interfaces/test_agent_runtime_cli.py`: added `test_run_scoped_tests_uses_compact_pytest_flags_and_validates_targets`.
   - `tests/unit/infrastructure/test_worker_images.py` & `tests/unit/workers/test_agent_runtime_worker.py`: updated exact pytest CLI flag assertions.
   - `tests/unit/application/runtime/test_local_test_retry.py`: added `test_sanitize_test_failure_summary_strips_warnings_and_pytest_pluggy_frames` and `test_compact_retry_prompt_omits_brief_note_and_tracks_previous_attempt`.
   - `tests/unit/application/runtime/test_scoped_test_selection.py`: added `test_excludes_live_postgres_tests_but_keeps_offline_migration_tests` and `test_stem_matching_uses_boundaries_with_ast_imports_primary`.

## Verification Evidence

Environment: Windows, `D:\WORK\Project\agent-workflow\.venv\Scripts\python.exe`, `PYTHONPATH=src`.

| Command | Exit | Result | Notes |
| --- | --- | --- | --- |
| `ruff check` (8 changed Python files) | `0` | `All checks passed!` | PASS |
| `ruff format --check` (8 changed Python files) | `0` | `8 files already formatted` | PASS |
| `pytest -q tests/unit/application/runtime/ tests/unit/interfaces/test_agent_runtime_cli.py tests/unit/infrastructure/test_worker_images.py tests/unit/workers/test_agent_runtime_worker.py` | `1` | `4 failed, 249 passed in 17.78s` | All 4 failures are pre-existing Windows host limitations (see below); hosted Linux CI required for full verification. |

Pre-existing Windows-only failures observed:
- `tests/unit/interfaces/test_agent_runtime_cli.py::test_frontend_build_artifacts_ignored_but_external_symlinks_rejected` — `OSError: [WinError 1314] A required privilege is not held by the client` (symlink creation without Developer Mode/elevation).
- `tests/unit/infrastructure/test_worker_images.py::test_worker_entrypoint_executes_scoped_smoke_target[agy-runtime]` — `OSError: [WinError 10106]` (test spawns subprocess without `SYSTEMROOT` in `env` on Windows).
- `tests/unit/infrastructure/test_worker_images.py::test_worker_entrypoint_executes_scoped_smoke_target[codex-runtime]` — same `WinError 10106`.
- `tests/unit/infrastructure/test_worker_images.py::test_worker_entrypoint_executes_scoped_smoke_target[gemini-runtime]` — same `WinError 10106`.

## Post-Merge Deployment Note

Post-merge local deploy must rebuild worker images because `src/agent_workflow/workers/agent_runtime/interfaces/cli.py` is baked into the worker runtime images:

```powershell
.\scripts\deploy-local.ps1 -Pull
```
