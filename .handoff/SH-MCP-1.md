# SH-MCP-1 — Handoff

- **Task:** `SH-MCP-1`
- **Repository:** `builacviet/agent-workflow`
- **Branch:** `codex/sh-mcp-1`
- **Base SHA:** `0e5cffd`

## Summary of Changes

1. Added immutable `TaskDetails` DTO in `src/agent_workflow/application/task/backlog_dtos.py` covering SQL columns (`task_id`, `status`, `current_head_sha`, `priority`, `parent_task_id`, `max_review_rounds`, `completed_review_rounds`, `created_at`, `updated_at`), full `tasks.metadata` (`title`, `description`, `acceptance_criteria`, `definition_of_done`, `repository`, `branch`, `base_sha`, `requested_effort`, `risk_level`, `require_verified_effort`, `context_paths`, `allowed_write_paths`, `phase_assignments`, `synthetic`), and `depends_on` / `dependencies_met`.
2. Added `get_task(task_id: str) -> TaskDetails | None` on `ITaskBacklogReader` and `PostgresTaskBacklogReader` (with `_parse_details_metadata`).
3. Added `GetTaskUseCase` (`src/agent_workflow/application/task/use_cases/get_task.py`) validating non-blank `task_id` and failing closed when not found.
4. Added `postgres_mcp_task_backlog_get` in `src/agent_workflow/composition/postgres_mcp.py`.
5. Exposed read-only MCP tool `get_task(task_id, ctx)` and `_task_details_response` in `src/agent_workflow/interfaces/mcp/tools.py` supporting all statuses including `DRAFT`.
6. Added unit tests in `tests/unit/application/task/test_get_task.py` and updated `LEGACY` tool set in `tests/unit/interfaces/test_mcp_techlead_integrations.py`.
