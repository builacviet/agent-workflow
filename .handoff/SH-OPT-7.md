# Handoff: SH-OPT-7 — Unified Protected Paths, Scoped Auto-Merge & MCP `suggest_task_paths` Gate

- **Task ID:** `SH-OPT-7`
- **Branch:** `codex/sh-opt-7`
- **Base SHA:** `730f929`
- **Repository:** `builacviet/agent-workflow`

## Summary of Changes

1. **AC1 — Single Source of Truth (`src/agent_workflow/domain/protected_paths.py`)**
   - Created pure-Python `domain/protected_paths.py` (mandatory R2 header, zero IO/ORM/HTTP imports) defining `PROTECTED_EXACT_PATHS`, `PROTECTED_PREFIXES`, `PROTECTED_GLOB_PATTERNS` (`compose*.yaml`), `normalize_repo_path`, `is_protected_path`, and `find_protected_paths`.
   - Covers `AGENTS.md`, `architecture/policy.toml`, `docs/architecture.md`, `docs/tech-lead-review-policy.md`, `pyproject.toml`, `tests/conftest.py`, prefixes `.github/workflows/`, `alembic/`, `docs/roles/`, `docs/conventions/`, `tests/policy/`, `docker/`, `nginx/`, `scripts/`, `src/agent_workflow/workers/trusted_git/`, `src/agent_workflow/contracts/`, and `compose*.yaml`.
   - Updated `write_path_suggester.py` and `bundle_builder.py` to import `is_protected_path` (and re-exported `PROTECTED_EXACT_PATHS` / `PROTECTED_PREFIXES` in `bundle_builder.py` for `context_compiler.py`), removing `_PROTECTED_TEST_TOKENS` heuristic.

2. **AC2 — Tightened `auto_merge_non_protected_tests` (`src/agent_workflow/application/task/write_path_suggester.py`)**
   - Restricted auto-merge to non-protected tests directly referenced by `allowed_write_paths` (and `reference_paths` on updates), never tests referenced solely by `context_paths`.
   - Excluded `tests/policy/` (protected) and `tests/e2e/` by default unless `allowed_write_paths` explicitly declares a `tests/e2e` scope.
   - Preserved full `suggested_missing_source_paths` and `suggested_missing_test_paths` reporting.

3. **AC3 — Hard Guard `allow_protected_paths=False` (`CreateTaskUseCase`, `UpdateTaskUseCase`, MCP, Web API)**
   - Added `allow_protected_paths: bool = False` to `CreateTaskInput`, `UpdateTaskInput`, MCP `create_task`/`update_task`, and Web API `CreateTaskRequest`/`UpdateTaskRequest`.
   - Both `CreateTaskUseCase` and `UpdateTaskUseCase` fail closed with `BusinessRuleError` listing violating protected paths when `allowed_write_paths` contains protected paths and `allow_protected_paths` is not `True`.

4. **AC4 — Read-only MCP Tool `suggest_task_paths` & Stateless `scope_digest` Gate (`src/agent_workflow/interfaces/mcp/tools.py`)**
   - Added `compute_scope_digest(paths)` in `write_path_suggester.py` (16-char SHA-256 over normalized sorted unique paths).
   - Added `@mcp.tool() suggest_task_paths(paths, ctx)` returning `primary`, `recommended_write_paths`, `recommended_context_paths`, `protected_paths_touched`, and `scope_digest`.
   - Enforced `scope_digest` validation in MCP `create_task` and `update_task` when `allowed_write_paths` is passed or `authorize=True`, without affecting Web Admin UI (`admin-ui` Authorize) or internal Python callers.

5. **AC5 — Scoped Tests (`tests/unit/<layer>/`)**
   - Added `tests/unit/domain/test_protected_paths.py`.
   - Updated and expanded `tests/unit/application/test_suggest_write_paths.py`, `tests/unit/application/task/test_create_task.py`, `tests/unit/application/task/test_update_task.py`, `tests/unit/application/test_review_bundle_builder.py`, `tests/unit/interfaces/test_mcp_task_backlog.py`, and `tests/unit/interfaces/web_api/test_web_api.py`.

## Verification Results

- `ruff check` on all 15 touched/added Python files: **PASS** (`All checks passed!`)
- `ruff format --check` on all 15 touched/added Python files: **PASS** (`15 files already formatted`)
- `pytest -q tests/policy tests/unit/domain/test_protected_paths.py tests/unit/application/test_suggest_write_paths.py tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py tests/unit/application/test_review_bundle_builder.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/web_api/test_web_api.py tests/unit/infrastructure/test_context_compiler.py`: **PASS** (`344 passed, 2 skipped, 1 warning in 124.04s`)
- Full `pytest` & PostgreSQL 16 integration suites: **NOT VERIFIED locally** (runs in hosted `pull_request` CI).
