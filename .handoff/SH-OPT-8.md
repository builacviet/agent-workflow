# Handoff: SH-OPT-8

## Task
- **Task ID:** `SH-OPT-8` (manual DEVELOPMENT fallback outside `--watch`; PostgreSQL Task DB `DRAFT`)
- **Repository:** `builacviet/agent-workflow`
- **Base SHA:** `59c0684`
- **Branch:** `codex/sh-opt-8`
- **Protected path authorization:** `docs/roles/worker-dev.md` explicitly authorized by Owner for this manual task.

## Changed Files
1. `docs/roles/worker-dev.md` — Updated `Scoped verification` to instruct dev workers to run all `tests/unit/...` entries listed in `allowed_write_paths` before exiting `code`, while continuing to forbid repository-wide full `pytest` and PG/Docker e2e tests inside the isolated container.
2. `src/agent_workflow/application/runtime/isolated_test.py` — Raised default `VerificationProfile.max_failures` and `compact_traceback(..., max_failures=...)` from `3` to `10`. Updated `compact_traceback()` to collect all `FAILED`/`ERROR` summary lines without capping by `max_failures` and to preserve all failing test names when truncating detail lines.
3. `src/agent_workflow/application/runtime/services/test_retry.py` — Raised `DEFAULT_MAX_FAILURE_SUMMARY_CHARS` from `4000` to `6000`. Added `_extract_short_summary_block()` and updated `sanitize_test_failure_summary()` to always preserve the full `short test summary info` block (all failing test names) when truncating, strictly after secret/DSN/PEM redaction.
4. `tests/unit/application/test_isolated_test.py` — Updated default `max_failures == 10` assertion, verified failing summary lines beyond `max_failures` are preserved while detailed failure blocks stay capped, and added a 14-failure truncation test.
5. `tests/unit/application/runtime/test_local_test_retry.py` — Added `test_sanitize_test_failure_summary_preserves_full_short_summary_and_redacts_secrets` covering `DEFAULT_MAX_FAILURE_SUMMARY_CHARS == 6000`, 14 failing tests with truncation, and secret/DSN redaction.
6. `tests/unit/infrastructure/test_verify_fast.py` — Updated expected pytest argument in `test_lint_autofix_and_scoped_pytest_pass_flow` from `--maxfail=3` to `--maxfail=10` to match the new `VerificationProfile.max_failures` default.
7. `.handoff/SH-OPT-8.md` — This handoff summary.

## AC Coverage
- **AC-01 (PASS):** `docs/roles/worker-dev.md` now instructs dev workers to run all `tests/unit/...` entries listed in `allowed_write_paths` before exiting `code`, while forbidding repo-wide full `pytest` and PG/Docker e2e tests.
- **AC-02 (PASS):** `VerificationProfile.max_failures` and `compact_traceback()` default `max_failures` raised `3 -> 10`; `DEFAULT_MAX_FAILURE_SUMMARY_CHARS` raised `4000 -> 6000`; both `compact_traceback()` and `sanitize_test_failure_summary()` preserve the full `short test summary info` / failing test names block on truncation with secret redaction applied first.
- **AC-03 (PASS locally; remote CI pending):** Unit tests updated/added in `tests/unit/application/test_isolated_test.py`, `tests/unit/application/runtime/test_local_test_retry.py`, and `tests/unit/infrastructure/test_verify_fast.py`. Layout policy (`tests/policy/test_test_layout.py`) passed. Remote `pull_request` CI is pending after Draft PR creation.

## Verification Commands & Results
Environment: Windows, Python `3.12.10`, pytest `9.2.0`, ruff `0.17.0`, worktree `d:\WORK\Project\agent-workflow\.worktrees\sh-opt-8` at base `59c0684`.

| Command | Exit | Result |
| --- | --- | --- |
| `pytest -q tests/policy` | `0` | `253 passed, 1 skipped in 17.41s` |
| `pytest -q tests/unit/application/test_isolated_test.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/infrastructure/test_verify_fast.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/infrastructure/test_controller_yaml_config.py` (initial run) | `1` | `1 failed, 307 passed in 8.50s` (caught `--maxfail=3` vs `--maxfail=10` in `test_verify_fast.py:142`) |
| `pytest -q tests/unit/application/test_isolated_test.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/infrastructure/test_verify_fast.py` (after fix) | `0` | `32 passed in 1.05s` |
| `ruff check src/agent_workflow/application/runtime/isolated_test.py src/agent_workflow/application/runtime/services/test_retry.py tests/unit/application/test_isolated_test.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/infrastructure/test_verify_fast.py` | `0` | `All checks passed!` |
| `ruff format --check src/agent_workflow/application/runtime/isolated_test.py src/agent_workflow/application/runtime/services/test_retry.py tests/unit/application/test_isolated_test.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/infrastructure/test_verify_fast.py` | `0` | `5 files already formatted` |

Full repository `pytest` and PostgreSQL 16 suites were NOT run locally; they run in hosted `pull_request` CI.

## Notes
- All modified paths are within `SH-OPT-8` `allowed_write_paths`.
- No database, Docker, or main-branch modifications were performed.
