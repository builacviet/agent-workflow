# SH-OBS-2 — Preserve Stderr Head+Tail & Retry Transient Network Errors Across All Workers

- Base: `1903a9b51c1398126e7e6a476bb994b56986d54f`
- Branch: `task/SH-OBS-2`

## Summary
- Updated `sanitize_stderr()` in `src/agent_workflow/workers/agent_runtime/application/executor_helpers.py` to preserve **both head and tail** (joined with ` ... `) after secret redaction so long stack traces no longer hide root causes like `TypeError: fetch failed`, `429`, or `503 Server Unavailable`. Applies to all built-in runtimes (`codex`, `agy`, `gemini`).
- Updated `is_transient_infra_error()` in `src/agent_workflow/application/runtime/services/transient_retry.py` to classify narrow transient network/upstream patterns (`fetch failed`, `econnreset`, `connection reset`, `503 server unavailable`, `502 bad gateway`, `504 gateway timeout`) as retryable while keeping auth/model/invalid-request exclusions fail-closed.
- Added unit tests in `test_transient_retry.py` and `test_gemini_executor.py`, and updated `test_codex_executor.py` to match the new head+tail contract.

## Verification
- Scoped pytest (`test_transient_retry.py`, `test_gemini_executor.py`, `test_codex_executor.py`, `test_agy_executor.py`): green.
- `ruff check` on all changed Python files: green.
- Zero DB migrations, zero protected paths modified.
