# SH-OBS-TIMEOUT-1 handoff

## Changes

- Updated `src/agent_workflow/application/runtime/phase_telemetry.py` so timeout classification uses explicit timeout metadata, `TimeoutError`/`subprocess.TimeoutExpired`, or a direct runtime/container timeout message. Arbitrary exception text is no longer scanned, so captured pytest output cannot turn a returncode=1 failure into a timeout.
- Added unit coverage in `tests/unit/application/runtime/test_phase_telemetry.py` for `stderr_tail` containing `outcome=timeout` and `deadline` with returncode=1, plus real timeout exception cases.

## Acceptance criteria

- PASS: Failed test output containing timeout/deadline words classifies as `failed`.
- PASS: `TimeoutError`, `subprocess.TimeoutExpired`, and a direct runtime deadline error classify as `timeout`.

## Verification

- NOT VERIFIED: `pytest -q tests/unit/application/runtime/test_phase_telemetry.py` — could not start; `pytest` is not installed/on PATH in this worker.
- NOT VERIFIED: `ruff check ...` and `ruff format --check ...` on the changed Python files — could not start; `ruff` is not installed/on PATH in this worker.
- PASS: `python3 -m compileall -q src/agent_workflow/application/runtime/phase_telemetry.py tests/unit/application/runtime/test_phase_telemetry.py` — syntax compilation succeeded.

---
## Controller Verification
- Worker handoff SHA: 24260a3034ab602aa1d2eac8cbb2cc905e57b222
- Branch: codex/sh-obs-timeout-1-classify-outcome
- Tests: python -m pytest -q -- tests/test_trusted_git_cache.py tests/unit/application/runtime/test_phase_telemetry.py: exit 0 in credential-free network-disabled test container
