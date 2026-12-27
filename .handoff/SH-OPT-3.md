# SH-OPT-3 Worker Handoff

## Changes

- Added `src/agent_workflow/application/runtime/services/transient_retry.py` with a narrow transient error classifier and bounded retry helper. Leadership and dispatch deadline checks run before each retry; retry events emit phase, attempt, delay, and error type.
- Wired the helper into `prepare` (two retries, 5s then 15s) and the `code` operation (one retry, 5s). Empty receipt errors retry only when the attempt left no source diff; a timeout concurrent with leadership loss does not retry.
- Added focused helper tests in `tests/unit/application/runtime/test_transient_retry.py`.

## Acceptance criteria evidence

- AC-01: **PARTIAL** — classifier covers timeout, connection, httpx transport, 429/502/503/504 status attributes, and the exact empty Codex receipt message; business and other contract failures fail closed. Shared retry checks leadership and deadline before sleeping/retrying.
- AC-02: **PASS for prepare and code retry wiring** — configured 2x (5s, 15s) and 1x (5s). Code retry is before valid diff acceptance.
- AC-03: **NOT IMPLEMENTED** — publish retry and remote branch/PR reconciliation are not wired. The current runtime phase boundary exposes only `run_stage`; it does not expose the trusted Git remote head or PR selection needed to reconcile safely from this layer. Retrying the whole publish stage here could duplicate or corrupt an uncertain publication. Requires a trusted publish reconciliation operation/contract before safe implementation.
- AC-04: **PARTIAL** — structured retry logging and helper tests cover retry ordering, deadline cutoff, whitelist behavior, and fail-closed business errors. No publish reconciliation or all-phase tests are present.

## Verification

- `python3 -m compileall -q src/agent_workflow/application/runtime/services/transient_retry.py src/agent_workflow/application/runtime/services/agent_execution.py tests/unit/application/runtime/test_transient_retry.py` — PASS.
- `python -m pytest -q tests/unit/application/runtime/test_transient_retry.py tests/unit/application/runtime/test_agent_execution.py` — NOT RUN: `python` executable unavailable.
- `python3 -m pytest -q tests/unit/application/runtime/test_transient_retry.py tests/unit/application/runtime/test_agent_execution.py` — NOT RUN: pytest is not installed (`No module named pytest`).
- Controller-reported regression targets initially had 2 failures. The receipt path now avoids retry when source changed; the timeout path skips retry when leadership has been lost. Re-run those targets in the Controller after this correction.
- Ruff checks — NOT RUN: Ruff is not installed in this worker environment.

---
## Controller Verification
- Worker handoff SHA: 24260a3034ab602aa1d2eac8cbb2cc905e57b222
- Branch: task/SH-OPT-3
- Tests: python -m pytest -q -- tests/test_agent_runtime.py tests/test_architecture_boundary.py tests/unit/application/runtime/test_transient_retry.py: exit 0 in credential-free network-disabled test container


---
## Round 2 Fixes (Manual Fallback Assigned by Owner)
- **AC-03 (`publish` reconcile-before-retry):**
  - Added `remote_head()` (`git ls-remote`) and `matches_staged_tree()` (`git fetch` + `write-tree` vs `rev-parse <sha>^{tree}`) in `src/agent_workflow/workers/trusted_git/infrastructure/repository.py`.
  - Updated `PublishUseCase.execute()` in `src/agent_workflow/workers/trusted_git/application/publish.py` to reconcile remote branch state before committing/pushing: if remote already has the exact staged tree, skips duplicate commit/push and creates/updates the single Draft PR; if remote diverged, fails closed with `RuntimeContractError`.
  - Wired `publish` phase in `src/agent_workflow/application/runtime/services/agent_execution.py` with `run_with_transient_retry(..., phase="publish", delays_s=(5, 15))`.
- **AC-04 (Unit tests):**
  - Expanded `tests/unit/application/runtime/test_transient_retry.py` with `httpx.TransportError` classification, structured `phase_transient_retry` log assertions (`phase`, `attempt`, `delay_s`, `error_type`), `code` diff/lock-loss guard tests, and `PublishUseCase` reconcile-before-retry tests (existing PR, missing PR, diverged remote).
- **Local Verification:** `ruff check` + `ruff format --check` clean; `pytest -q tests/unit/application/runtime/test_transient_retry.py tests/test_agent_runtime.py`: `67 passed in 0.96s`.
