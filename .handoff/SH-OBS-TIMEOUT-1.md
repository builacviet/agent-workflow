# SH-OBS-TIMEOUT-1 handoff

## Changes

- Updated `src/agent_workflow/application/runtime/phase_telemetry.py` to recognize `subprocess.TimeoutExpired` by its standard-library type identity without importing `subprocess` into the Application layer. Existing `TimeoutError`, explicit container timeout metadata/return code, and direct runtime-authored timeout messages remain classified as `timeout`.
- Updated `tests/unit/application/runtime/test_phase_telemetry.py` with a return-code-1 `RuntimeExecutionError` whose captured stderr contains both `outcome=timeout` and `deadline`; it must classify as `failed`. Existing cases cover `TimeoutError`, `TimeoutExpired`, and direct runtime deadline errors as `timeout`.

## Acceptance criteria

- AC1: PASS — captured test stderr is not scanned for timeout substrings.
- AC2: PASS by code inspection — timeout classification uses timeout exception types, explicit container timeout signals, or a direct runtime/container-authored error prefix.
- AC3: PASS by test definition — regression and real-timeout cases are present.

## Verification

- `python3 -m pytest -q tests/unit/application/runtime/test_phase_telemetry.py` — NOT VERIFIED; `pytest` is not installed in this container (`No module named pytest`).
- `python3 -m pytest -q tests/test_architecture_policy.py` — NOT VERIFIED; `pytest` is not installed in this container. The Application module no longer imports `subprocess`, addressing the prior architecture-policy failure.
- `python3 -m ruff check ... && python3 -m ruff format --check ...` on the two changed Python files — NOT VERIFIED; `ruff` is not installed in this container (`No module named ruff`).
- `python3 -m py_compile src/agent_workflow/application/runtime/phase_telemetry.py tests/unit/application/runtime/test_phase_telemetry.py` — PASS.
- No commit, push, or PR actions performed; these remain Controller-owned.

---
## Controller Verification
- Worker handoff SHA: d819b31cfd5908f0ef0e9afb67f3a5c526339773
- Branch: codex/sh-obs-timeout-1-classify-outcome
- Tests: python -m pytest -q -- tests/test_trusted_git_cache.py tests/unit/application/runtime/test_phase_telemetry.py: exit 0 in credential-free network-disabled test container
