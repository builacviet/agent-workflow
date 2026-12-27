# SH-REL-1 handoff

## Changes

- `src/agent_workflow/application/ci/use_cases/reconcile_ci.py`: retained the existing leadership-scoped periodic PR closure reconciliation and made its cadence configurable from 180 to 300 seconds, defaulting to 240 seconds.
- `tests/unit/application/ci/test_reconcile_ci.py`: added cadence and invalid-configuration coverage. Existing tests already cover missed-webhook closure recovery and API-confirmed idempotent recording.

## Acceptance criteria

- AC-01: **PARTIAL**. Existing reconciliation already polls current PR bindings, validates GitHub state, records MERGED/CANCELLED closure idempotently, and promotion after closure is already wired. Cadence now defaults to 240 seconds and is configurable within 180–300 seconds at the use-case constructor. This task's allowed paths exclude CLI/Composition wiring, so no external runtime setting was added.
- AC-02: **NOT VERIFIED / NOT IMPLEMENTED**. The allowed paths omit watch/Composition wiring and the runtime/container adapter needed to prove a worker container is no longer running. Implementing recovery without that check could block a live worker. No orphan dispatch recovery was added.
- AC-03: **PARTIAL**. The existing PR closure path is leadership-fenced and repository writes are idempotent. Orphan recovery fencing/idempotency is not implemented because AC-02 could not be safely wired in the authorized paths.
- AC-04: **PARTIAL**. Existing missed-webhook tests remain; added interval bounds/default-path coverage. No orphan recovery unit tests are possible without the recovery implementation and container-presence port.

## Verification

- `pytest -q tests/unit/application/ci/test_reconcile_ci.py` — NOT RUN: shell reported `pytest: not found`.
- `python -m pytest -q tests/unit/application/ci/test_reconcile_ci.py` — NOT RUN: shell reported `python: not found`.
- `python3 -m pytest -q tests/unit/application/ci/test_reconcile_ci.py` — NOT RUN: Python reported `No module named pytest`.
- `python3 -m ruff check src/agent_workflow/application/ci/use_cases/reconcile_ci.py tests/unit/application/ci/test_reconcile_ci.py` — NOT RUN: Python reported `No module named ruff`.
- `python3 -m ruff format --check src/agent_workflow/application/ci/use_cases/reconcile_ci.py tests/unit/application/ci/test_reconcile_ci.py` — NOT RUN: Python reported `No module named ruff`.

Controller should run scoped tests and Ruff checks in its verification environment. End-to-end AC-02 requires an authorized scope amendment for the relevant watch/composition and runtime/container-presence paths.

## CI repair follow-up

- Updated `tests/test_pg_ci_state.py` missed-closure fixture to age `pr_checked_at` by 241 seconds. The reconciliation cadence now defaults to 240 seconds, so the previous 61-second offset did not make the binding due and the PostgreSQL Controller CI evidence job failed.
- CI evidence inspected: `PostgreSQL Alembic migration` failed at its `Test PostgreSQL Controller CI evidence` step, which runs `python -m pytest -q tests/test_pg_ci_state.py`; prior migration, dispatch, and webhook steps passed. The public check annotation contained no individual assertion details.
- Verification: NOT RUN in this worker; the Controller owns scoped test execution. Rerun `python -m pytest -q tests/test_pg_ci_state.py` and the PostgreSQL Alembic migration gate.

---
## Controller Verification
- Worker handoff SHA: d9980f59f65134aeb8a776540507c835c749dc82
- Branch: task/SH-REL-1
- Tests: python -m pytest -q -- tests/integration/postgres/test_ci_main_head_promotion_live.py tests/test_agent_runtime.py tests/test_agent_runtime_wire.py tests/test_agy_plugin.py tests/test_ci_gate.py tests/test_ci_only_controller.py tests/test_context_compiler.py tests/test_controller_watch_loop.py tests/test_device_auth.py tests/test_gemini_plugin.py tests/test_github_app_checks.py tests/test_http_deadline.py tests/test_pg_ci_auto_repair.py tests/test_pg_ci_leadership.py tests/test_pg_ci_state.py tests/test_pg_controller_composition.py tests/test_pg_controller_leadership.py tests/test_pg_dispatch_adapter.py tests/test_pg_dispatch_ledger.py tests/test_pg_leadership.py tests/test_pg_worker_wiring.py tests/test_sh04b1_enhancements.py tests/test_worker_images.py tests/unit/application/ci/test_reconcile_ci.py tests/unit/application/ci/test_request_ci_repair.py tests/unit/application/controller/test_run_watch_loop.py tests/unit/infrastructure/database/test_ci_error_translation.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/runtime/test_dynamic_dispatch_resolution.py tests/unit/observability/test_error_logging_and_container_diagnostics.py: exit 0 in credential-free network-disabled test container

---
## Controller Verification
- Worker handoff SHA: 4b1a66e6ac16747f933d57d29e18897f9f216e2b
- Branch: task/SH-REL-1
- Tests: python -m pytest -q -- tests/integration/postgres/test_ci_main_head_promotion_live.py tests/test_agent_runtime.py tests/test_agent_runtime_wire.py tests/test_agy_plugin.py tests/test_ci_gate.py tests/test_ci_only_controller.py tests/test_context_compiler.py tests/test_controller_watch_loop.py tests/test_device_auth.py tests/test_gemini_plugin.py tests/test_github_app_checks.py tests/test_http_deadline.py tests/test_pg_ci_auto_repair.py tests/test_pg_ci_leadership.py tests/test_pg_ci_state.py tests/test_pg_controller_composition.py tests/test_pg_controller_leadership.py tests/test_pg_dispatch_adapter.py tests/test_pg_dispatch_ledger.py tests/test_pg_leadership.py tests/test_pg_worker_wiring.py tests/test_sh04b1_enhancements.py tests/test_worker_images.py tests/unit/application/controller/test_run_watch_loop.py tests/unit/infrastructure/database/test_ci_error_translation.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/runtime/test_dynamic_dispatch_resolution.py: exit 0 in credential-free network-disabled test container
