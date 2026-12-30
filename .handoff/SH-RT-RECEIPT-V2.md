# SH-RT-RECEIPT-V2 handoff

## Change in this retry

- `src/agent_workflow/infrastructure/runtime/plugin_helpers.py`: receipt validation now requires the final non-empty output line (after filtering legacy `WFC_TELEMETRY:` lines) to be a JSON object receipt. Noise before a receipt remains accepted; unexpected trailing text or malformed trailing JSON fails closed.

## Acceptance coverage

- This corrects the failing trailing-text regression in `test_worker_cli_code_emits_telemetry_without_breaking_wire_output` while preserving last-line receipt extraction for noisy worker stdout.

## Verification

- Attempted all authorized unit targets with `pytest -q ...`; unavailable because `pytest` is not installed in this container (`pytest: not found`).
- Retried via `python3 -m pytest -q ...`; unavailable because Python reports `No module named pytest`.
- Ruff lint and format checks could not run because neither the `ruff` executable nor the `ruff` Python module is installed.
- Controller must run the scoped tests and Ruff checks in its prepared environment.

---
## Controller Verification
- Worker handoff SHA: 465aeee075cf24bcbfcb4561401b9e1d34860617
- Branch: task/SH-RT-RECEIPT-V2
- Tests: python -m pytest -q -- tests/unit/application/runtime/test_phase_telemetry.py tests/unit/application/test_agent_runtime_wire.py tests/unit/contracts/test_agent_runtime_contract.py tests/unit/infrastructure/test_agy_executor.py tests/unit/infrastructure/test_codex_executor.py tests/unit/infrastructure/test_gemini_executor.py tests/unit/infrastructure/test_worker_receipt_diagnostics.py tests/unit/workers/test_agent_runtime_worker.py: exit 0 in credential-free network-disabled test container
