# SH-ARCH-3 handoff

- Restored `WorkflowStatus` and `DispatchStatus` re-exports from `domain.states`, importing the canonical contract definitions. Kept `CiVerdict` in the domain module.
- AC-01: canonical enums are defined in `contracts/workflow_states.py`.
- AC-02: domain compatibility re-exports restored.
- AC-03: trusted_git publish path already uses `WorkflowStatus` enum constants; no other matching status magic string comparisons/assignments were found there.
- AC-04/05: existing `tests/unit/test_worker_contract_boundary.py` checks import boundaries, identity of re-exports, and status magic strings across workers.

Verification: attempted `pytest ...` (pytest executable unavailable), then `python3 -m pytest ...` (pytest module unavailable). Ruff could not be reached because the combined command stopped at the missing pytest executable. No test results are claimed.

---
## Controller Verification
- Worker handoff SHA: 79fe0fba86ecc54fbb42d5b3ef3a00b52682fb05
- Branch: task/SH-ARCH-3
- Tests: python -m pytest -q -- tests/integration/postgres/test_ci_main_head_promotion_live.py tests/integration/postgres/test_sqlalchemy_uow_live.py tests/integration/postgres/test_task_authorization_live.py tests/test_agent_runtime.py tests/test_agent_runtime_wire.py tests/test_agent_workflow.py tests/test_agy_plugin.py tests/test_architecture_boundary.py tests/test_context_compiler.py tests/test_domain_states.py tests/test_gemini_plugin.py tests/test_mcp_reopen_blocked_task.py tests/test_mcp_task_backlog.py tests/test_mcp_workflow_tools.py tests/test_pg_ci_auto_repair.py tests/test_pg_ci_state.py tests/test_pg_dispatch_adapter.py tests/test_pg_workflow_adapter.py tests/test_prompt_instruction_injection.py tests/test_review_bundle_builder.py tests/test_runtime_plugins.py tests/test_sh04b1_enhancements.py tests/test_tl_reviewer_runtime.py tests/test_trusted_git_cache.py tests/unit/application/ci/test_reconcile_ci.py tests/unit/application/ci/test_record_ci_evidence.py tests/unit/application/review/test_get_review_context.py tests/unit/application/review/test_get_review_result.py tests/unit/application/review/test_github_review_publisher.py tests/unit/application/review/test_list_review_queue.py tests/unit/application/review/test_review_writes.py tests/unit/application/review/test_run_review_pass.py tests/unit/application/review/test_submit_review.py tests/unit/application/runtime/test_agent_execution.py tests/unit/application/runtime/test_corrective_comment.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/application/runtime/test_phase_telemetry.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/application/task/test_create_task.py tests/unit/application/task/test_list_tasks.py tests/unit/application/task/test_reopen_blocked_task.py tests/unit/application/task/test_update_task.py tests/unit/test_worker_contract_boundary.py: exit 0 in credential-free network-disabled test container
