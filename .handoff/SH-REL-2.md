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
