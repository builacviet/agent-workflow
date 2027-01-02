# SH-OBS-3 handoff

Status: PARTIAL — scope amendment required for container-to-Host error transport.

Changed files:
- `src/agent_workflow/contracts/agent_runtime.py`: dedicated WorkerErrorCode StrEnum, immutable canonical retry policy table and delays helper, optional validated response metadata, legacy mapping compatibility. Rejects unknown codes, non-boolean flags, inconsistent policy metadata and error metadata on success.
- `src/agent_workflow/workers/agent_runtime/application/executor_helpers.py`: shared Codex/Agy/Gemini classification, typed SafeRuntimeExecutionError attributes and structured log metadata. Permanent failures take precedence; actual subprocess timeouts use the one-retry timeout policy. Classifies complete stderr before sanitized diagnostics are truncated; does not expose raw stderr.
- `src/agent_workflow/application/runtime/services/transient_retry.py`: typed metadata takes precedence, invalid/permanent metadata fails closed even with a permissive custom callback, per-code retry caps apply in addition to caller caps, leadership/budget checks run before and after backoff. Existing legacy fallback retained for absent metadata. Rejects nonfinite delays.
- Tests: `tests/unit/contracts/test_agent_runtime_contract.py`, `tests/unit/application/runtime/test_transient_retry.py`, `tests/unit/infrastructure/test_codex_executor.py`, `tests/unit/infrastructure/test_agy_executor.py`, `tests/unit/infrastructure/test_gemini_executor.py`, `tests/unit/interfaces/test_agent_runtime_cli.py`.

AC coverage:
- PASS: exact eight enum values, retryability/count policy, typed metadata validation, legacy receipts accepted without optional fields, zero DB migrations.
- PASS: worker-side error classification across three runtimes (Agy/Gemini code and review), long stderr classification, timeout/permanent precedence, bounded/redacted diagnostics.
- PASS: Host retry utility prefers typed metadata when supplied, denies permanent/unknown/invalid metadata, enforces per-code caps and dispatch fences.
- NOT IMPLEMENTED: emitting structured failure receipts from CLI and extracting/validating metadata onto Host exceptions across the real container boundary. This is required for AC2 and end-to-end AC3; the task is not complete.

Scope blocker and requested narrow amendment:
- `src/agent_workflow/workers/agent_runtime/interfaces/main.py` catches SafeRuntimeExecutionError and writes only human-readable stderr, with no failure receipt on stdout.
- `src/agent_workflow/workers/agent_runtime/interfaces/cli.py` review failure handling also writes only diagnostics.
- `src/agent_workflow/infrastructure/runtime/sandbox.py` raises on nonzero container exit before returning captured output; it must preserve/validate structured error metadata or delegate decoding safely.
- `src/agent_workflow/infrastructure/runtime/plugin_helpers.py` validates only successful receipts and discards metadata when constructing WorkerResult; admission identity checks must precede accepting error metadata.
- `src/agent_workflow/infrastructure/runtime/docker_runtime.py` may require coordination to validate failure receipts against the admitted dispatch/spec before rethrowing typed Host errors.
These files are outside allowed_write_paths. No changes were made to them. Request authorization for these exact transport paths (and applicable HIGH trust-boundary review) before completing transport. Existing authorized contract encode_response/decode_response still reject nonzero exits; this intentionally avoids partially changing the success-only transport contract without its consumers. No monkeypatches, side channels or Host reclassification workaround were introduced.

Verification:
- Base supplied by Controller: `408db03b47ecf14bb35d1be6a7a6b23abc2a377d`; tested working files have no Git SHA in this isolated container.
- Initial `python` command was unavailable; system `python3` has no pytest/Ruff. Used preinstalled `/opt/testenv/bin/python` and `/opt/testenv/bin/ruff`.
- Initial scoped pytest: 10 failed, 143 passed (stopped at maxfail=10), due to inherited WFC_PLUGIN_EFFORT conflicting with Codex fixture expectations. No production code was changed to accommodate that environment.
- `env -u WFC_PLUGIN_EFFORT /opt/testenv/bin/python -m pytest -q --tb=short --disable-warnings --maxfail=10 tests/unit/contracts/test_agent_runtime_contract.py tests/unit/application/runtime/test_transient_retry.py tests/unit/infrastructure/test_codex_executor.py tests/unit/infrastructure/test_agy_executor.py tests/unit/infrastructure/test_gemini_executor.py tests/unit/interfaces/test_agent_runtime_cli.py`: PASS, final rerun 283 passed in 33.30s (including final timeout-precedence/log-metadata adjustment). Earlier environment-isolated run: 283 passed in 36.08s.
- `/opt/testenv/bin/ruff check src/agent_workflow/contracts/agent_runtime.py src/agent_workflow/workers/agent_runtime/application/executor_helpers.py src/agent_workflow/application/runtime/services/transient_retry.py tests/unit/contracts/test_agent_runtime_contract.py tests/unit/application/runtime/test_transient_retry.py tests/unit/infrastructure/test_codex_executor.py tests/unit/infrastructure/test_agy_executor.py tests/unit/infrastructure/test_gemini_executor.py tests/unit/interfaces/test_agent_runtime_cli.py`: PASS, all checks passed (after import fixes).
- `/opt/testenv/bin/ruff format --check` with the same nine Python paths: PASS, 9 files already formatted.
- NOT VERIFIED: real container transport, full repository tests, PostgreSQL/Docker e2e, Controller verification and remote pull_request CI. No DB migrations, Git operations or publication performed.

---
## Controller Verification
- Worker handoff SHA: 408db03b47ecf14bb35d1be6a7a6b23abc2a377d
- Branch: task/SH-OBS-3
- Tests: python -m pytest -q -- tests/integration/postgres/test_pg_worker_wiring.py tests/policy/test_architecture_boundary.py tests/policy/test_prompt_instruction_injection.py tests/unit/application/runtime/test_phase_telemetry.py tests/unit/application/runtime/test_transient_retry.py tests/unit/application/test_agent_runtime.py tests/unit/application/test_agent_runtime_wire.py tests/unit/application/test_runtime_budget.py tests/unit/contracts/test_agent_runtime_contract.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/test_agy_executor.py tests/unit/infrastructure/test_agy_plugin.py tests/unit/infrastructure/test_codex_executor.py tests/unit/infrastructure/test_device_auth.py tests/unit/infrastructure/test_gemini_executor.py tests/unit/infrastructure/test_gemini_plugin.py tests/unit/infrastructure/test_runtime_plugins.py tests/unit/infrastructure/test_tl_reviewer_runtime.py tests/unit/infrastructure/test_worker_images.py tests/unit/infrastructure/test_worker_receipt_diagnostics.py tests/unit/interfaces/test_agent_runtime_cli.py tests/unit/observability/test_error_logging_and_container_diagnostics.py tests/unit/workers/test_agent_runtime_worker.py tests/unit/workers/test_cli_usage_parser.py: exit 0 in credential-free network-disabled test container
