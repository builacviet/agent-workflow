# SH-ARCH-1 handoff

## Summary
- Moved shared worker primitives into `src/agent_workflow/contracts/`:
  - `contracts/exceptions.py` (domain + application errors, self-contained)
  - `contracts/workflow_identity.py`
  - `contracts/budget.py`
  - `contracts/github_app_credentials.py`
- Preserved backward-compatible re-exports at the original locations (`application/exceptions.py`, `domain/exceptions.py`, `domain/workflow_identity.py`, `budget.py` including `time`, `github_app_credentials.py`).
- Updated all 15 files under `workers/agent_runtime/` and `workers/trusted_git/` to import only from `agent_workflow.contracts.*` and themselves.
- Updated `workers/trusted_git/main.py` `_is_safe_diagnostic_exception` to recognize `DomainError`/`BusinessRuleError` from `agent_workflow.contracts.exceptions` as well as `agent_workflow.domain.exceptions`.
- Cleaned all 4 Worker Dockerfiles (`agy-runtime`, `codex-runtime`, `gemini-runtime`, `trusted-git`) to copy only `__init__.py`, `contracts/`, and the worker directory, plus added build-time import smoke tests (`RUN python3 -c "import ..."`).
- Added AST boundary test `tests/unit/test_worker_contract_boundary.py`.

## Verification
- `pytest -q tests/unit/test_worker_contract_boundary.py tests/test_trusted_git_boundary.py tests/test_runtime_budget.py tests/test_agent_workflow.py` → `97 passed in 4.58s`
- `ruff check --fix` on all touched Python files → `0 remaining`
- Windows note: `test_trusted_git_cache.py` (2 exec-bit/read-only `.git/objects` assertions) and `test_worker_config.py` (2 `os.symlink` `WinError 1314`) fail only due to Windows host constraints; full Linux verification runs in `pull_request` CI.
