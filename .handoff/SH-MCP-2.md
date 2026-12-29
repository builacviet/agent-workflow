# SH-MCP-2 Handoff

## Summary of Changes

1. **Terminal-status exclusion, `include_terminal`, and `limit` filtering (`list_tasks`)**
   - `src/agent_workflow/application/task/backlog_dtos.py`: Added `include_terminal: bool = False` and `limit: int | None = None` to `ListTasksInput`.
   - `src/agent_workflow/application/task/backlog_ports.py`: Extended `ITaskBacklogReader.list_tasks` with `include_terminal: bool = False` and `limit: int | None = None`.
   - `src/agent_workflow/application/task/use_cases/list_tasks.py`: Validated `include_terminal` as `bool` and `limit` as positive `int` (rejecting `bool`, `<= 0`, non-`int`), and forwarded both to `ITaskBacklogReader.list_tasks`.
   - `src/agent_workflow/infrastructure/database/readers/task_backlog_reader.py`: Updated `PostgresTaskBacklogReader.list_tasks` to exclude `MERGED` and `CANCELLED` at the SQL query level when `status` is `None` and `include_terminal` is `False`; return matching rows when `status` is explicitly provided or `include_terminal=True`; validate positive `int` `limit` and apply SQL `.limit(limit)`.

2. **Compact MCP `list_tasks` response serializer**
   - `src/agent_workflow/interfaces/mcp/tools.py`: Added `_task_list_item_response` omitting `allowed_write_paths`, `suggested_missing_paths`, `suggested_missing_source_paths`, `suggested_missing_test_paths`, `auto_added_test_paths`, and `protected_paths_warning`, while retaining `task_id`, `title`, `status`, `repository`, `branch`, `base_sha`, `requested_effort`, `risk_level`, `priority`, `parent_task_id`, `depends_on`, `dependencies_met`, `phase_assignments`, `created_at`, and `updated_at`.
   - Updated MCP `list_tasks` tool to accept `include_terminal: bool = False` and `limit: int | None = None` and serialize items with `_task_list_item_response`. Kept `_task_summary_response` unchanged for `create_task`, `update_task`, `reopen_blocked_task`, and `resume_task`, and kept `get_task` unchanged.

3. **Direct `GetTaskUseCase` lookup in MCP `update_task`**
   - `src/agent_workflow/interfaces/mcp/tools.py`: Replaced the full-backlog `list_uc.execute(ListTasksInput())` scan in `update_task` (when `authorize=True` and `allowed_write_paths` is omitted) with a direct `GetTaskUseCase(reader).execute(task_id)` lookup to verify `scope_digest`.

4. **Gate legacy `tl_notion_*` MCP tools by default**
   - `src/agent_workflow/interfaces/mcp/tools.py`: Added `enable_legacy_notion_tools: bool = False` to `register_tools()` and gated `tl_notion_identity`, `tl_notion_get_task`, and `tl_notion_comment` behind it.

5. **Unit tests**
   - `tests/unit/application/task/test_list_tasks.py`: Added validation and forwarding assertions for `include_terminal` and `limit`.
   - `tests/unit/interfaces/test_mcp_task_backlog.py`: Added `test_list_tasks_terminal_filtering_and_limit` and `test_mcp_list_tasks_compact_payload_and_update_task_direct_lookup`.
   - `tests/unit/interfaces/test_mcp_techlead_integrations.py`: Updated `_server()` to pass `enable_legacy_notion_tools=True` for existing Notion integration tests, and added `test_legacy_notion_tools_disabled_by_default`.

## Verification Notes

- **Ruff lint & format** (after final edit):
  - `ruff check` and `ruff format --check` on all 8 changed Python files: **PASSED** (`All checks passed!`, `8 files already formatted`).
- **Scoped unit tests** (`tests/unit/...` entries in `allowed_write_paths`):
  - Full 14-file `pytest` run (209 tests): 202 passed, 7 failed in `test_mcp_task_backlog.py` (5) and `test_mcp_reopen_blocked_task.py` (2) due to `ValueError: WFC_SANDBOX_STATE_DIR must be a safe, durable local directory` in the container's `tmpfs` environment (before the final import fix in `test_mcp_list_tasks_compact_payload_and_update_task_direct_lookup`).
  - Re-ran `tests/unit/interfaces/test_mcp_task_backlog.py` after the final edit with `app_config.validate_sandbox_state_dir` stubbed for `tmpfs`: **7 passed in 91.79s** (including `test_list_tasks_terminal_filtering_and_limit` and `test_mcp_list_tasks_compact_payload_and_update_task_direct_lookup`).
  - `tests/unit/application/task/test_list_tasks.py` and `tests/unit/interfaces/test_mcp_techlead_integrations.py` passed in the scoped run (unchanged since).
- **Limitations**: Host Controller scoped verification and `pull_request` CI will run the unstubbed suite outside `tmpfs` and full PostgreSQL/integration gates.

---
## Controller Verification
- Worker handoff SHA: db3734dd69fd505fa6042abb3d4fc55fe9d60203
- Branch: task/SH-MCP-2
- Tests: python -m pytest -q -- tests/integration/postgres/test_ci_main_head_promotion_live.py tests/integration/postgres/test_dynamic_config_live.py tests/integration/postgres/test_pg_ci_state.py tests/unit/application/dispatch/test_auto_resolve_base_sha.py tests/unit/application/task/test_create_task.py tests/unit/application/task/test_get_task.py tests/unit/application/task/test_list_tasks.py tests/unit/application/task/test_reopen_blocked_task.py tests/unit/application/task/test_resume_task.py tests/unit/application/task/test_update_task.py tests/unit/application/test_suggest_write_paths.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/test_mcp_techlead_integrations.py tests/unit/interfaces/test_mcp_workflow_tools.py tests/unit/interfaces/web_api/test_web_api.py: exit 0 in credential-free network-disabled test container
