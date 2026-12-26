# SH-ARCH-3 handoff

- Canonical `WorkflowStatus` and `DispatchStatus` live in `contracts/workflow_states.py`; the contracts package exports both, and `domain.states` re-exports the same enum objects for compatibility.
- Trusted Git worker code uses canonical enum constants. The unit AST boundary check scans all workers for direct status comparisons or assignments against workflow/dispatch status strings and checks worker import isolation.
- AC-01/02: covered by canonical enum definitions, package exports, domain re-exports, and identity assertions.
- AC-03/04/05: covered by trusted Git enum use and `tests/unit/test_worker_contract_boundary.py`.

## Verification

- `python3 -m compileall -q src/agent_workflow/contracts src/agent_workflow/domain/states.py src/agent_workflow/workers/trusted_git tests/unit/test_worker_contract_boundary.py` — PASS.
- Direct invocation of all five checks in `test_worker_contract_boundary.py` — PASS.
- Pytest and Ruff are unavailable in this worker container; no pytest or Ruff result is claimed.
- Controller reported the prior Draft PR's architecture import/cycle policy CI check failed. That gate could not be run here (`python` and pytest are unavailable); the specific CI failure detail was not included in the task payload.

---
## Controller Verification
- Worker handoff SHA: b56a28c9bfcd37d8bbfa7d10b94fbffb185855e3
- Branch: task/SH-ARCH-3
- Tests: python -m pytest -q -- tests/integration/postgres/test_ci_main_head_promotion_live.py tests/integration/postgres/test_sqlalchemy_uow_live.py tests/integration/postgres/test_task_authorization_live.py tests/test_agent_runtime.py tests/test_agent_runtime_contract.py tests/test_agent_runtime_wire.py tests/test_agent_runtime_worker.py tests/test_agent_workflow.py tests/test_agy_executor.py tests/test_agy_plugin.py tests/test_architecture_boundary.py tests/test_codex_executor.py tests/test_context_compiler.py tests/test_domain_states.py tests/test_gemini_executor.py tests/test_gemini_plugin.py tests/test_mcp_reopen_blocked_task.py tests/test_mcp_task_backlog.py tests/test_mcp_workflow_tools.py tests/test_pg_ci_auto_repair.py tests/test_pg_ci_state.py tests/test_pg_dispatch_adapter.py tests/test_pg_workflow_adapter.py tests/test_prompt_instruction_injection.py tests/test_review_bundle_builder.py tests/test_runtime_plugins.py tests/test_tl_reviewer_runtime.py tests/test_worker_images.py tests/unit/application/dispatch/test_run_dispatch_pass.py tests/unit/application/runtime/test_phase_telemetry.py tests/unit/observability/test_error_logging_and_container_diagnostics.py tests/unit/test_agent_runtime_cli.py tests/unit/test_worker_contract_boundary.py tests/unit/workers/test_cli_usage_parser.py: exit 0 in credential-free network-disabled test container
