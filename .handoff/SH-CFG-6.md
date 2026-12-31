# Handoff — SH-CFG-6

## Summary of Changes

- [`src/agent_workflow/domain/runtime/dynamic_config.py`](src/agent_workflow/domain/runtime/dynamic_config.py):
  - Added `_ROLE_EXCLUDED_AGENT_SUFFIXES` mapping (`"dev": ("-review", "-reviewer")`, `"reviewer": ("-dev", "-coder")`) and `_agent_matches_role(agent_id, role)`.
  - Updated `snapshot_phase_assignments()` (`choose()`) to skip agents that do not match the requested `role`, preventing cross-role selection (including under `rotation_key` hash rotation) while still allowing neutral agent IDs without those suffixes and failing closed via `BusinessRuleError` when no role-compatible candidate remains.
- [`tests/unit/infrastructure/runtime/test_dynamic_config.py`](tests/unit/infrastructure/runtime/test_dynamic_config.py):
  - Updated `test_snapshot_phase_assignments_never_pairs_suffix_with_conflicting_effort` `strict_agy_reviewer` case to use role-compatible agent IDs (`codex-dev` and `agy-review`).
  - Added `test_snapshot_phase_assignments_excludes_cross_role_agent_suffixes` (verifying `dev.code` excludes `*-review`/`*-reviewer`, `reviewer.review` excludes `*-dev`/`*-coder`, and neutral IDs remain eligible).
  - Added `test_snapshot_phase_assignments_fails_closed_when_no_role_compatible_agent` (verifying `BusinessRuleError` when no role-compatible agent remains for `dev.code` or `reviewer.review`).
- [`tests/unit/application/task/test_create_task.py`](tests/unit/application/task/test_create_task.py):
  - Added `test_authorize_never_selects_cross_role_agents_when_sharing_model` (verifying `CreateTaskUseCase` authorization across multiple `rotation_key`s and fail-closed `BusinessRuleError` with zero commits when only cross-role agents exist).

## Acceptance Criteria Coverage

- **AC-1:** `snapshot_phase_assignments()` excludes `*-review`/`*-reviewer` for `role='dev'` and `*-dev`/`*-coder` for `role='reviewer'`, while allowing neutral agent IDs. (`PASS`)
- **AC-2:** Regression unit tests added in `tests/unit/infrastructure/runtime/test_dynamic_config.py` and `tests/unit/application/task/test_create_task.py` covering shared-model rotation, neutral IDs, and fail-closed errors. (`PASS`)
- **AC-3:** No DB schema migration or public API changes; Ruff checks/formatting pass; handoff updated and Round 1 finding `SH-CFG-6-R1` reconciled. (`PASS`)

## Round 1 Finding Resolution (`SH-CFG-6-R1`)

In Round 1, the dev container reported `146 passed, 3 failed` while the Controller's separate test container reported `exit 0` for the same 6-file pytest command. Those two results came from different container environments:
- In the isolated `dev.code` container, `/home/coder` is mounted on `tmpfs`, so 3 pre-existing tests in `tests/unit/infrastructure/runtime/test_dynamic_dispatch_resolution.py` that call `AppConfig.from_env({})` (which validates `/home/coder/.agent-workflow/sandbox-fences`) fail with `ValueError: WFC_SANDBOX_STATE_DIR must be a safe, durable local directory`.
- In the Controller's credential-free, network-disabled test container (where `Path.home()` is on a non-`tmpfs` filesystem) and in GitHub `pull_request` CI, all 149 tests in the 6-file selection pass (`exit 0`).

## Verification (Round 2, Dev Container)

- `ruff check src/agent_workflow/domain/runtime/dynamic_config.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/application/task/test_create_task.py` — `PASS` (`All checks passed!`, exit `0`)
- `ruff format --check src/agent_workflow/domain/runtime/dynamic_config.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/application/task/test_create_task.py` — `PASS` (`3 files already formatted`, exit `0`)
- `python -m pytest -q -- tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py tests/unit/application/test_suggest_write_paths.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/interfaces/web_api/test_web_api.py` — `PASS` (`129 passed, 1 warning`, exit `0`)
- `python -m pytest -q -- tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py tests/unit/application/test_suggest_write_paths.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/runtime/test_dynamic_dispatch_resolution.py tests/unit/interfaces/web_api/test_web_api.py` — `146 passed, 3 failed` (exit `1`)
  - **Dev container `tmpfs` limitation:** All 3 failures are pre-existing `AppConfig.from_env({})` calls in `tests/unit/infrastructure/runtime/test_dynamic_dispatch_resolution.py` (`test_runtime_registry_loads_new_catalog_models_and_respects_disabled_efforts`, `test_runtime_registry_refresh_observes_catalog_changes_without_restart`, `test_dispatch_shares_preflight_registry_and_lazily_loads_catalog`) failing at `validate_sandbox_state_dir` because `/home/coder` is `tmpfs` in this container.
  - The Controller's own post-handoff test container run (appended below by the Controller) and GitHub `pull_request` CI provide the authoritative `exit 0` verification of the full 6-file selection.

---
## Controller Verification
- Worker handoff SHA: bcd1cfc0f977879932d08f9963ef0d299c2a70c3
- Branch: task/SH-CFG-6
- Tests: python -m pytest -q -- tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py tests/unit/application/test_suggest_write_paths.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/runtime/test_dynamic_dispatch_resolution.py tests/unit/interfaces/web_api/test_web_api.py: exit 0 in credential-free network-disabled test container
