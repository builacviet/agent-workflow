# SH-TEST-5 handoff

## Changes
- `src/agent_workflow/workers/agent_runtime/interfaces/cli.py`: accepts spaces inside bracketed parametrized pytest node IDs; invalid scoped requests report a safe reason code and rejected target count without echoing input.
- `src/agent_workflow/application/runtime/services/test_retry.py`: raises the default sanitized failure summary limit to 16,000 characters.
- `src/agent_workflow/interfaces/cli/watch_controller.py`: tracks warned dispatch IDs for the full watch session, including exception notices, to deduplicate repeated blocked warnings across ticks.
- Updated the three scoped unit test files for node IDs, safe rejection diagnostics, summary retention and cross-tick warning deduplication.

## Acceptance criteria
- Parametrized IDs containing spaces are accepted, while existing traversal and metacharacter rejection cases remain covered.
- Failure summaries default to 16,000 characters; the existing full short-summary preservation and redaction checks remain in place, with added long-context coverage.
- Existing blocked dispatch IDs are warned once across two watch ticks; exception notice handling shares the session-level deduplication set.

## Verification
- `python3 -m py_compile` on the three changed implementation modules and three changed unit test modules: PASS.
- Scoped pytest command: NOT VERIFIED; `pytest` is not installed (`python3 -m pytest` reports `No module named pytest`).
- Ruff lint/format: NOT VERIFIED; Ruff is not installed (`python3 -m ruff` reports `No module named ruff`).
- No database or Docker tests run.

---
## Controller Verification
- Worker handoff SHA: 3830b722ca86d8b5a84e7dcc985d28a45ba39577
- Branch: task/SH-TEST-5
- Tests: python -m pytest -q -- tests/integration/postgres/test_pg_worker_wiring.py tests/policy/test_architecture_boundary.py tests/policy/test_prompt_instruction_injection.py tests/unit/application/review/test_run_review_pass.py tests/unit/application/runtime/test_agent_execution.py tests/unit/application/runtime/test_corrective_comment.py tests/unit/application/runtime/test_handoff_only_escalation.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/application/runtime/test_phase_telemetry.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/application/runtime/test_transient_retry.py tests/unit/application/test_agent_runtime.py tests/unit/application/test_controller_watch_loop.py tests/unit/application/test_dispatch_runtime_handoff_enhancements.py tests/unit/infrastructure/logging/test_structured_logger.py tests/unit/infrastructure/test_agy_executor.py tests/unit/infrastructure/test_codex_executor.py tests/unit/infrastructure/test_context_compiler.py tests/unit/infrastructure/test_controller_yaml_config.py tests/unit/infrastructure/test_gemini_executor.py tests/unit/interfaces/test_agent_runtime_cli.py tests/unit/interfaces/test_ci_only_controller.py tests/unit/observability/test_error_logging_and_container_diagnostics.py tests/unit/workers/test_agent_runtime_worker.py tests/unit/workers/test_cli_usage_parser.py: exit 0 in credential-free network-disabled test container
