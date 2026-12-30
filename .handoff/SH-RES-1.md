# SH-RES-1 handoff

## Changes

- `src/agent_workflow/application/runtime/services/agent_execution.py`: records a host test-pass receipt (including the tested source digest and publish test summary); pre-push `retry_publish` locates and validates the unique preserved dispatch source before running only the publish stage. Missing or ambiguous source/evidence fails with a reopen-and-rerun message.
- `tests/unit/application/runtime/test_agent_execution.py`: covers pre-push source reuse, fail-closed missing evidence, unchanged post-push routing, and the null `current_head_sha`/nonempty `input_sha` publish payload.
- `frontend/src/components/TaskDetailView.tsx`: keeps Retry Publish available for publish-transient failures even without a prior published head.
- The pre-push retry does not call the existing retry-evidence writer, which requires a prior published HEAD; post-push evidence recording remains unchanged.

## Acceptance criteria

- Pre-push retry reuses preserved source and skips code/test: implemented; unit test added.
- Missing preserved source or verified test-pass evidence fails closed with actionable guidance: implemented; unit test added.
- Post-push retry behavior remains on its existing path: implemented; regression test added.
- UI exposes Retry Publish for pre-push publish failures: implemented.
- Empty SHA is not sent as publish `input_sha`: publish request uses the validated dispatch `input_sha`; unit assertion added for the null-head case.

## Verification

- `python3 -m compileall -q src/agent_workflow/application/runtime/services/agent_execution.py tests/unit/application/runtime/test_agent_execution.py tests/unit/application/task/test_resume_task.py` — PASS.
- `ruff check` and `ruff format --check` — NOT VERIFIED; Ruff is not installed in the worker container.
- Scoped pytest — NOT VERIFIED; pytest is not installed in the worker container.
- Frontend typecheck/build — NOT VERIFIED; frontend dependencies are not installed in the worker container.
