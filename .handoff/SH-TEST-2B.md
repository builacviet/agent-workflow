# Handoff: SH-TEST-2B — Two-Stage Node-Level Fast Retry & Mandatory Full Confirm Gate

## Summary

- **Task:** `SH-TEST-2B`
- **Base:** `0451cb370e15b9807c474904aa11562b8b6cc298` (`origin/main`)
- **Branch:** `task/SH-TEST-2B`
- **Risk:** `MEDIUM` (no DB migrations, no protected paths)

## Changes

1. **Strict pytest node ID validation (`isolated_test.py` & `workers/agent_runtime/interfaces/cli.py`)**
   - Added `is_valid_test_node_id` and `is_valid_test_target` in `src/agent_workflow/application/runtime/isolated_test.py`, keeping `is_valid_test_target_relpath` strictly for file paths.
   - Accepts safe pytest node IDs (`tests/.../test_*.py::test_name`, `tests/.../test_*.py::ClassName::test_name`, and safe parametrized suffixes) while failing closed on shell metacharacters, control chars, traversal (`..`), leading dashes (`-`), invalid file prefixes, empty node segments, empty `[]`, whitespace, and backslashes.
   - Implemented the matching self-contained `_is_valid_test_target` check in `src/agent_workflow/workers/agent_runtime/interfaces/cli.py` to preserve worker architecture import boundaries (`tests/policy/test_architecture_policy.py` forbids importing `agent_workflow.application` from `workers/agent_runtime/interfaces/cli.py`).

2. **Node ID extraction & repeated-node helper (`test_retry.py`)**
   - Added `extract_failed_test_node_ids(exc=None, *, summary=None)` in `src/agent_workflow/application/runtime/services/test_retry.py`, reusing `extract_failed_test_nodes`, strictly filtering through `is_valid_test_node_id`, and falling back safely to `extract_failed_test_paths` when node IDs cannot be parsed or fail validation.
   - Added `is_repeated_failing_node_set(previous_nodes, current_nodes)` to detect exact repeated non-empty failing node sets across consecutive retry rounds.

3. **Two-stage `local_test_retry` flow, confirm-pass re-entry & repeated-node early stop (`agent_execution.py`)**
   - Preserves and refreshes `full_scoped_targets` across retry rounds using `_merge_scoped_test_targets` (retaining initial scoped targets plus any newly changed paths).
   - Runs Stage 1 (`fast_retry`) over validated failing node IDs (or fallback failing file paths) via `_filter_fast_retry_targets`.
   - Once Stage 1 passes, automatically runs Stage 2 (`full_confirm`) over all `full_scoped_targets` before allowing receipt creation or publish.
   - Confirm-pass failures re-enter the retry loop cleanly, update `fast_retry_targets` to the newly revealed failures, and respect `MAX_LOCAL_TEST_RETRIES`, leadership, and deadline checks.
   - Stops early (`local_test_retry_same_nodes`) when the exact same non-empty failing node set repeats across consecutive retry rounds without progress, even when assertion message text differs.

4. **Unit tests**
   - `tests/unit/application/test_isolated_test.py`: added parametrized positive/negative node ID and target validation tests.
   - `tests/unit/interfaces/test_agent_runtime_cli.py`: added node ID accept/reject CLI tests.
   - `tests/unit/application/runtime/test_local_test_retry.py`: updated retry assertions for the mandatory Stage 2 confirm pass; added tests for `extract_failed_test_node_ids` + fallback, `is_repeated_failing_node_set`, two-stage fast-retry -> full confirm pass, confirm-pass failure re-entry and exhaustion, and repeated-node early stop.
   - `tests/unit/application/runtime/test_scoped_test_selection.py`: updated `test_execute_phases_narrows_broad_tests_and_retry_targets` for Stage 1 node ID -> Stage 2 full confirm pass.

## Verification Evidence

Environment: Windows, Python 3.12 (`PYTHONPATH=src`).

| Command | Exit | Result | Notes |
| --- | --- | --- | --- |
| `python -m ruff check <changed files>` | `0` | `All checks passed!` | PASS |
| `python -m ruff format --check <changed files>` | `0` | `8 files already formatted` | PASS |
| `python -m pytest -q tests/unit/application/runtime/ tests/unit/application/test_isolated_test.py tests/unit/interfaces/test_agent_runtime_cli.py tests/unit/workers/test_agent_runtime_worker.py tests/policy/test_architecture_policy.py -k "not test_frontend_build_artifacts_ignored_but_external_symlinks_rejected"` | `0` | `316 passed, 1 deselected in 14.48s` | PASS (`test_frontend_build_artifacts_ignored_but_external_symlinks_rejected` fails on Windows without symlink privilege: `WinError 1314`; not modified by this task) |

## Post-Merge Deploy Note

Post-merge local deploy **must rebuild worker images**:

```powershell
.\scripts\deploy-local.ps1 -Pull
```
