# SH-REL-1 handoff

## Changes

- Added `ExpiredActiveDispatch`, stale dispatch listing and atomic expired dispatch recovery to `dispatch_ledger.py`. Recovery checks `ACTIVE`, slot and deadline again under row lock, synchronizes the task to `BLOCKED`, records one `ORPHAN_DISPATCH_RECOVERED` event, and releases the slot only for persisted `PRE_LAUNCH` claims.
- Added `RecoverOrphanDispatchesUseCase` with a 60-second default grace period, Controller dispatch leadership fencing, injected worker-presence check and Owner notification after a successful state transition. Repeat runs do not notify when the ledger reports no transition.
- Added application unit tests for expired orphan recovery orchestration, live worker preservation, idempotent notification behavior, leadership loss and grace validation. Added SQLite-backed ledger tests for stale detection, both dispatch state outcomes, task synchronization, slot behavior and idempotency.
- Existing GitHub PR reconciliation cadence is still configurable at the application use-case boundary (180–300 seconds, default 240 seconds) and its prior missed-webhook coverage remains in place.

## Acceptance criteria

- AC-01: **PARTIAL**. Existing fallback reconciliation polls and records GitHub PR closure idempotently, with a bounded 240-second default interval. `--watch`/Composition configuration paths are not authorized, so runtime cadence wiring is still absent.
- AC-02: **PARTIAL**. The recovery use case and atomic ledger transition are implemented. The authorized paths exclude the concrete worker-container presence adapter and watch/Composition wiring, so the new use case cannot be invoked by `--watch` in this diff. Non-pre-launch stale dispatches are conservatively `BLOCKED` with their slot held because persisted state does not identify whether publication began; only persisted `PRE_LAUNCH` rows become `PRE_PUBLISH_BLOCKED` and release their slot.
- AC-03: **PARTIAL**. Recovery is leadership fenced, deadline rechecked under row lock, query timeout applied to candidate reads, transitions are idempotent, and notifications occur only after a transition. Full watch integration and worker presence adapter behavior are not verified.
- AC-04: **PARTIAL**. Added focused unit and ledger tests for orphan recovery and retained existing missed-webhook tests. Tests could not run in this worker because `pytest` is not installed.

## Verification

- `python3 -m compileall -q src/agent_workflow/application/dispatch/ports.py src/agent_workflow/application/dispatch/recover_orphan_dispatches.py src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py tests/unit/application/dispatch/test_recover_orphan_dispatches.py tests/test_pg_dispatch_ledger.py` — PASS.
- `python3 -m pytest -q tests/unit/application/dispatch/test_recover_orphan_dispatches.py tests/test_pg_dispatch_ledger.py` — NOT VERIFIED: Python reported `No module named pytest`.
- Ruff check/format — NOT VERIFIED: Ruff is not installed in this worker.

Controller should run the scoped tests and Ruff checks in its verification environment. AC-01/AC-02 completion also requires authorized `--watch`/Composition and runtime container-presence paths.

## Local failure retry correction

- Updated `list_expired_active` to issue PostgreSQL transaction isolation SQL only on PostgreSQL; SQLite-backed ledger tests can exercise the query without sending unsupported SQL.
- Fixed `test_live_worker_is_preserved` to clear the fixture's iterable mock `side_effect`, which otherwise takes precedence over the test's `return_value`.
- Verification: `python3 -m compileall -q src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py tests/unit/application/dispatch/test_recover_orphan_dispatches.py` — PASS.
- Verification: `python3 -m pytest -q tests/unit/application/dispatch/test_recover_orphan_dispatches.py tests/test_pg_dispatch_ledger.py` — NOT VERIFIED; this worker's `/usr/bin/python3` has no `pytest` module. Ruff is also unavailable.

---
## Controller Verification
- Worker handoff SHA: 1860ad34ac770341a2e9e2fe8612d98c479f6010
- Branch: task/SH-REL-1
- Tests: python -m pytest -q -- tests/test_pg_dispatch_ledger.py tests/unit/application/dispatch/test_recover_orphan_dispatches.py: exit 0 in credential-free network-disabled test container

## Option B Resolution (Post-Escalation Completion)

- Merged `origin/main` (`9302c3a`, including `SH-TEST-1` and `SH-OPT-7`) into `task/SH-REL-1` cleanly (auto-resolved moved PG tests under `tests/integration/postgres/`).
- Added concrete fail-safe `DockerWorkerPresence` adapter (`src/agent_workflow/infrastructure/runtime/worker_presence.py`) implementing `IWorkerPresence` using both `org.agent-workflow.sandbox.dispatch` label and `my-wfc-<dispatch_id>-` name checks (returns `True` on Docker error/timeout so live workers are never falsely recovered).
- Wired `create_orphan_recovery_use_case` onto `compose_dispatch_execution` (`src/agent_workflow/composition/dispatch_deps.py`) and invoked it at the start of each `dispatch_tick` in `src/agent_workflow/interfaces/cli/watch_controller.py`.
- Wired optional `WFC_PR_RECONCILIATION_INTERVAL_SECONDS` (bounded 180–300s, default 240s) into `create_ci_reconcile_use_case` / `compose_ci_execution` (`src/agent_workflow/composition/ci_deps.py`).
- Added unit tests in `tests/unit/infrastructure/test_worker_presence.py`.
