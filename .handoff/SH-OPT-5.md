# SH-OPT-5 — Auto-Resolve `base_sha` at Dispatch Claim for READY Tasks

- **Branch:** `codex/sh-opt-5-auto-resolve-base-sha`
- **Base SHA:** `bd64026e0d11802d5b5659fd5c427664962cef94`
- **Route:** Manual fallback explicitly assigned by Owner after autonomous worker hit `local_test_retry_exhausted`.

## Summary of Changes
1. **Alembic & ORM:** Added `alembic/versions/pg02n_ready_null_base_sha.py` and updated `Task` check constraint in `src/agent_workflow/infrastructure/database/models.py` to allow `READY` tasks with `branch IS NOT NULL` and `base_sha IS NULL`.
2. **Task Authorization:** Updated `resolve_authorized_status` in `src/agent_workflow/application/task/use_cases/create_task.py` so `dependencies_met=True` + `branch IS NOT NULL` transitions directly to `READY` even when `base_sha is None`.
3. **Dispatch Auto-Resolve (backward-compatible):**
   - Added `IBaseShaResolver` protocol in `src/agent_workflow/application/dispatch/ports.py`.
   - Added read-only `needs_base_sha()` and `resolved_base_sha` support in `src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py`.
   - Updated `RunDispatchPassUseCase` in `src/agent_workflow/application/dispatch/run_dispatch_pass.py` to resolve `base_sha` outside DB transactions/advisory locks only when `base_sha_resolver` is configured and a `READY` task needs it, keeping existing 3-arg `claim` fakes compatible.
4. **MCP Hard Guard:** Added `pin_base_sha: bool = False` to `create_task` and `update_task` in `src/agent_workflow/interfaces/mcp/tools.py` (fail-closed if non-empty `base_sha` is passed without `pin_base_sha=True`; `base_sha=""` clears to `None` on `DRAFT`).
5. **Web Admin UI:** Updated `frontend/src/components/TaskDetailView.tsx` to display `Auto (main @ dispatch)` when `base_sha` is null on `DRAFT`/`READY`, and `Pinned: <short_sha>` when pinned.
6. **Docs:** Updated `docs/roles/tech-lead.md` Task creation checklist with `base_sha = null` default and `pin_base_sha=True` rule.
7. **Tests:** Updated `test_create_task.py` and `test_update_task.py` assertions for the new `READY` + `TASK_AUTHORIZED` behavior.

## Round 1 Review Fixes Addressed
1. **[BLOCKER] Concrete `IBaseShaResolver` adapter + Composition wiring:** Added `TrustedGitHubBaseShaResolver` in `src/agent_workflow/infrastructure/git/github_base_sha_resolver.py` and wired it into `create_dispatch_use_case()` in `src/agent_workflow/composition/dispatch_deps.py`.
2. **[MAJOR] Atomic `TaskEvent` + post-`blocking_replay` mutation:** Deferred `task.base_sha` pin and added `TaskEvent(action="BASE_SHA_AUTO_RESOLVED", ...)` atomically after `blocking_replay` passes in `src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py`.
3. **[MAJOR] `needs_base_sha()` PG read-only profile + `slot == 1` guard:** Added `SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY`, `set_workflow_query_timeout`, `check_deadline()`, and early `AgentDispatch.slot == 1` check.
4. **[MAJOR] Unit tests for AC #9 (2)–(6):** Added `tests/unit/application/dispatch/test_auto_resolve_base_sha.py` (7 tests covering dispatch resolver gating, fail-closed errors, `TrustedGitHubBaseShaResolver`, MCP `pin_base_sha` guard/clear, and `pg02n_ready_null_base_sha` migration).

## Verification
- `ruff check` & `ruff format --check` on all changed Python files: `All checks passed!` / `already formatted`.
- `pytest -q tests/unit/application/dispatch/test_auto_resolve_base_sha.py`: `7 passed in 2.66s`.
- `pytest -q tests/test_pg_migrations.py -k "matches_model_and_factory"`: `4 passed`.
- Hosted `pull_request` CI runs full pytest, ruff, frontend build/typecheck, and PG16 migration + live integration suite on the pushed HEAD.
