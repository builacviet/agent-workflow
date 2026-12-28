# SH-REL-2 worker handoff

## Changes

- Changed files: `src/agent_workflow/application/task/backlog_dtos.py`, `backlog_ports.py`, `use_cases/resume_task.py`, `src/agent_workflow/application/runtime/services/agent_execution.py`, `src/agent_workflow/infrastructure/database/repositories/task_backlog_repository.py`, `src/agent_workflow/composition/postgres_mcp.py`, `mcp_deps.py`, `web_api_deps.py`, `src/agent_workflow/interfaces/mcp/tools.py`, `mcp/server.py`, `interfaces/web_api/app.py`, `interfaces/web_api/schemas.py`, `frontend/src/api/client.ts`, `frontend/src/components/TaskDetailView.tsx`, and focused tests under `tests/unit/application/task`, `tests/unit/application/runtime`, `tests/unit/interfaces`, and `tests/unit/infrastructure`.
- Added `ResumeTaskUseCase` and immutable input DTO, with mode and protected-path validation, phase assignment validation, task summary output, same-UoW persistence, stale blocked-dispatch acknowledgement, and `TASK_RESUMED` audit event recording.
- Added PostgreSQL task resume persistence without schema changes. `extra_review_round` retains the two-round maximum and resets completed rounds to 1.
- Wired MCP `resume_task` behind workflow and Tech Lead authorization and exposed `POST /api/tasks/{task_id}/resume`.
- Added a Smart Resume modal with mode, reason, added paths, optional phase assignment JSON, and explicit Owner confirmation controls.
- Distinguished handoff-only output from `no_code_changes_in_corrective_round` when a prior head exists; included a redacted, bounded handoff excerpt in dispatch detail.
- Updated MCP tool inventory assertions and added focused use-case, endpoint, MCP-routing, and diagnosis tests.

## Acceptance evidence

- AC-01: Implemented; prior-head diagnosis and sanitized handoff excerpt are in `agent_execution.py`.
- AC-02: `resume_code` and `extra_review_round` transitions are implemented. **`retry_publish` remains incomplete:** it currently returns the task to `READY`, which does not guarantee a publish-only dispatch or zero LLM tokens. The existing runtime pipeline always performs prepare/code/test/review/publish and has no supported publish-only resume contract. This needs a separate authorized runtime/dispatch change before AC-02 can be marked PASS.
- AC-03: Protected write paths fail closed without explicit Owner confirmation; dispatch release, event audit, metadata and task state share one UoW.
- AC-04: MCP, Web API and UI wiring added.
- AC-05: Focused tests added and tool count/set updated to 16 including `resume_task`.

## Verification

- `python3 -m compileall -q src/agent_workflow/application/task src/agent_workflow/infrastructure/database/repositories/task_backlog_repository.py src/agent_workflow/composition/postgres_mcp.py src/agent_workflow/composition/mcp_deps.py src/agent_workflow/composition/web_api_deps.py src/agent_workflow/interfaces/mcp src/agent_workflow/interfaces/web_api src/agent_workflow/application/runtime/services/agent_execution.py tests/unit/application/task/test_resume_task.py tests/unit/application/runtime/test_handoff_only_escalation.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_techlead_integrations.py tests/unit/interfaces/web_api/test_web_api.py tests/unit/infrastructure/test_agent_workflow.py`: PASS (syntax compilation).
- `python3 -m pytest -q tests/unit/application/task/test_resume_task.py tests/unit/application/runtime/test_handoff_only_escalation.py`: NOT VERIFIED; `pytest` is not installed in this worker image.
- Ruff check/format: NOT VERIFIED; `ruff` is not installed in this worker image.
- `npm run build` in `frontend`: NOT VERIFIED; build stopped because `tsc` is not installed.
- No PostgreSQL integration tests were run in this worker.

## Local retry follow-up

- Fixed the scoped performance failure in `tests/unit/application/test_suggest_write_paths.py::test_no_scope_explosion_on_real_repo_and_fast_runtime`: the second reference scan in `auto_merge_non_protected_tests` now scans `tests/` only, since source suggestions were already computed by `task_warnings`.
- Manual real-repository timing via the same test inputs: PASS, 8.110 seconds (<10 second threshold), 0 auto-added tests, 2 protected paths.
- `python3 -m compileall -q src/agent_workflow/application/task/write_path_suggester.py`: PASS.
- `pytest -q tests/unit/application/test_suggest_write_paths.py`: NOT VERIFIED; `pytest` is not installed in this worker image.
- `ruff check` and `ruff format --check` on the changed module: NOT VERIFIED; `ruff` is not installed in this worker image.

---
## Controller Verification
- Worker handoff SHA: 195c811e6cda17f04198e51fc03d0469fa787ee4
- Branch: task/SH-REL-2
- Tests: python -m pytest -q -- tests/unit/application/runtime/test_handoff_only_escalation.py tests/unit/application/task/test_resume_task.py tests/unit/application/test_suggest_write_paths.py tests/unit/infrastructure/test_agent_workflow.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_techlead_integrations.py tests/unit/interfaces/web_api/test_web_api.py: exit 0 in credential-free network-disabled test container

## Corrective worker update for review findings

- `retry_publish` now persists a one-shot intent in task metadata. The dispatch claim consumes and clears that intent transactionally, then `AgentExecutionService` runs only the publish stage. The result must retain the exact tested HEAD; host runtime evidence is copied only from prior host test evidence for that exact HEAD. Missing prior evidence or a changed HEAD fails closed.
- `TASK_RESUMED.added_allowed_write_paths` now records only request paths absent from the prior allowed scope. The use case passes that delta explicitly to the repository.
- Focused regression coverage was added for the publish-only stage selection and the allowed-path delta.
- Verification: `python3 -m compileall -q` on changed Python files passed. `python -m pytest ...` could not start (`python` is unavailable); `python3 -m pytest ...` could not start (`pytest` is not installed). Ruff is unavailable. PostgreSQL integration behavior and exact-HEAD evidence-copy behavior remain NOT VERIFIED in this worker.

## Follow-up review-finding verification

- Confirmed the checked-out implementation consumes the persisted `retry_publish` marker in `PostgresDispatchLedgerRepository.claim()` and projects it into `DispatchClaim.resume_mode`; `AgentExecutionService` then runs only the `publish` stage and records host evidence only when the resulting HEAD equals the tested input SHA and prior host evidence exists for that exact SHA.
- Confirmed `ResumeTaskUseCase` computes the set difference between requested paths and prior `allowed_write_paths` and passes that delta to repository persistence; `TASK_RESUMED.added_allowed_write_paths` serializes that delta.
- Added an offline dispatch-ledger regression test proving `retry_publish` is projected into exactly one claim and removed from task metadata as part of claim.
- `python3 -m compileall -q src/agent_workflow/application/task/use_cases/resume_task.py src/agent_workflow/application/runtime/services/agent_execution.py src/agent_workflow/infrastructure/database/repositories/task_backlog_repository.py src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py tests/unit/application/task/test_resume_task.py tests/unit/application/runtime/test_agent_execution.py tests/integration/postgres/test_pg_dispatch_ledger.py`: PASS.
- `python -m pytest -q tests/unit/application/task/test_resume_task.py tests/unit/application/runtime/test_agent_execution.py tests/unit/application/dispatch/test_run_dispatch_pass.py`: NOT RUN; `python` is unavailable.
- `python3 -m pytest -q tests/unit/application/task/test_resume_task.py tests/unit/application/runtime/test_agent_execution.py tests/unit/application/dispatch/test_run_dispatch_pass.py`: NOT RUN; `pytest` is not installed.
- Ruff check/format: NOT RUN; `ruff` is unavailable.
- The reviewed implementation fixes were already present in the supplied tree; this follow-up adds the dispatch-ledger consumption regression test. PostgreSQL integration behavior remains NOT VERIFIED in this worker.

---
## Controller Verification
- Worker handoff SHA: 88673bbe8c9509b17b79433a86a6cf5ede023c09
- Branch: task/SH-REL-2
- Tests: python -m pytest -q -- tests/integration/postgres/test_ci_main_head_promotion_live.py tests/integration/postgres/test_dynamic_config_live.py tests/integration/postgres/test_pg_ci_state.py tests/integration/postgres/test_pg_controller_composition.py tests/integration/postgres/test_pg_controller_leadership.py tests/integration/postgres/test_pg_dispatch_adapter.py tests/integration/postgres/test_pg_dispatch_ledger.py tests/integration/postgres/test_pg_worker_wiring.py tests/integration/postgres/test_pg_workflow_adapter.py tests/policy/test_architecture_boundary.py tests/policy/test_prompt_instruction_injection.py tests/policy/test_test_layout.py tests/unit/application/dispatch/test_auto_resolve_base_sha.py tests/unit/application/dispatch/test_recover_orphan_dispatches.py tests/unit/application/dispatch/test_run_dispatch_pass.py tests/unit/application/runtime/test_agent_execution.py tests/unit/application/runtime/test_corrective_comment.py tests/unit/application/runtime/test_handoff_only_escalation.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/application/runtime/test_phase_telemetry.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/application/runtime/test_transient_retry.py tests/unit/application/task/test_get_task.py tests/unit/application/task/test_reopen_blocked_task.py tests/unit/application/task/test_resume_task.py tests/unit/application/test_agent_runtime.py tests/unit/application/test_agent_runtime_wire.py tests/unit/application/test_controller_watch_loop.py tests/unit/application/test_dispatch_runtime_handoff_enhancements.py tests/unit/application/test_suggest_write_paths.py tests/unit/domain/test_protected_paths.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/runtime/test_dynamic_dispatch_resolution.py tests/unit/infrastructure/test_agy_plugin.py tests/unit/infrastructure/test_context_compiler.py tests/unit/infrastructure/test_device_auth.py tests/unit/infrastructure/test_gemini_plugin.py tests/unit/infrastructure/test_http_deadline.py tests/unit/infrastructure/test_worker_images.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/test_mcp_techlead_integrations.py tests/unit/interfaces/test_mcp_workflow_tools.py tests/unit/interfaces/web_api/test_web_api.py tests/unit/interfaces/web_api/test_web_api_phases.py tests/unit/notifications/test_owner_notifier.py tests/unit/observability/test_error_logging_and_container_diagnostics.py: exit 0 in credential-free network-disabled test container

---
## Controller Verification
- Worker handoff SHA: d6628e4a71d2f6a54a13ca9f6f13d80ec5f56fa3
- Branch: task/SH-REL-2
- Tests: python -m pytest -q -- tests/integration/postgres/test_pg_dispatch_ledger.py tests/integration/postgres/test_pg_worker_wiring.py tests/integration/postgres/test_pg_workflow_adapter.py tests/policy/test_architecture_boundary.py tests/policy/test_prompt_instruction_injection.py tests/policy/test_test_layout.py tests/unit/application/dispatch/test_auto_resolve_base_sha.py tests/unit/application/runtime/test_agent_execution.py tests/unit/application/runtime/test_corrective_comment.py tests/unit/application/runtime/test_handoff_only_escalation.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/application/runtime/test_phase_telemetry.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/application/runtime/test_transient_retry.py tests/unit/application/task/test_get_task.py tests/unit/application/task/test_reopen_blocked_task.py tests/unit/application/test_agent_runtime.py tests/unit/application/test_dispatch_runtime_handoff_enhancements.py tests/unit/application/test_suggest_write_paths.py tests/unit/domain/test_protected_paths.py tests/unit/infrastructure/test_context_compiler.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/test_mcp_techlead_integrations.py tests/unit/interfaces/test_mcp_workflow_tools.py tests/unit/interfaces/web_api/test_web_api.py tests/unit/interfaces/web_api/test_web_api_phases.py: exit 0 in credential-free network-disabled test container

## Final review-finding follow-up

- Added a `ResumeTaskUseCase` regression test confirming `retry_publish` returns the task to `READY`, passes the one-shot mode to persistence, and preserves the existing task description.
- Confirmed existing coverage checks the other half of the path: `PostgresDispatchLedgerRepository.claim()` consumes the marker once, and `AgentExecutionService` invokes only the `publish` stage (no code/test/review LLM stage). The allowed-path audit test confirms only newly added paths are passed to repository persistence.
- `python3 -m compileall -q` on the resume use case, runtime, repositories, and focused tests: PASS.
- `python3 -m pytest -q tests/unit/application/task/test_resume_task.py tests/unit/application/runtime/test_agent_execution.py tests/integration/postgres/test_pg_dispatch_ledger.py`: NOT VERIFIED; `pytest` is not installed in this worker image.
- Ruff check/format: NOT VERIFIED; `ruff` is not installed in this worker image.

---
## Controller Verification
- Worker handoff SHA: beed4375bd7f8a455b87d87dc48f6dd6cb4849fa
- Branch: task/SH-REL-2
- Tests: python -m pytest -q -- tests/integration/postgres/test_pg_worker_wiring.py tests/integration/postgres/test_pg_workflow_adapter.py tests/policy/test_architecture_boundary.py tests/policy/test_prompt_instruction_injection.py tests/policy/test_test_layout.py tests/unit/application/dispatch/test_auto_resolve_base_sha.py tests/unit/application/runtime/test_agent_execution.py tests/unit/application/runtime/test_corrective_comment.py tests/unit/application/runtime/test_handoff_only_escalation.py tests/unit/application/runtime/test_local_test_retry.py tests/unit/application/runtime/test_phase_telemetry.py tests/unit/application/runtime/test_scoped_test_selection.py tests/unit/application/runtime/test_transient_retry.py tests/unit/application/task/test_get_task.py tests/unit/application/task/test_reopen_blocked_task.py tests/unit/application/task/test_resume_task.py tests/unit/application/test_agent_runtime.py tests/unit/application/test_dispatch_runtime_handoff_enhancements.py tests/unit/application/test_suggest_write_paths.py tests/unit/domain/test_protected_paths.py tests/unit/infrastructure/test_context_compiler.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/test_mcp_techlead_integrations.py tests/unit/interfaces/test_mcp_workflow_tools.py tests/unit/interfaces/web_api/test_web_api.py tests/unit/interfaces/web_api/test_web_api_phases.py: exit 0 in credential-free network-disabled test container
