# SH-CFG-1 Handoff

Rescued from `dispatch=935c601dba444b7aaf9763adb636f74e` (`codex-dev` / `gpt-6-luna` / `high`) and completed manually by TL with Owner approval to wire the missing cross-layer paths outside the original `allowed_write_paths`.

## Summary of Changes

- **Host Controller (`src/agent_workflow/infrastructure/runtime/registry.py`)**: `apply_dynamic_config_overrides` logs a `WARNING` and skips unreferenced orphaned DB `agent_configs` rows instead of crashing `--watch`; active `role_routing` references to unknown agents still fail closed.
- **Dynamic Config Delete (`dynamic_config_ports.py`, `use_cases/dynamic_config.py`, `dynamic_config_repository.py`)**: added `DeleteAgentConfigUseCase` and `delete_agent` persistence, failing closed with `BusinessRuleError` if any `role_routing` row still references the agent.
- **Admin API (`web_api/app.py`, `web_api/server.py`, `composition/web_api_deps.py`)**:
  - Added `GET /api/agent-catalog` returning valid YAML catalog entries (`id`, `runtime`, `provider`, `allowed_models`, `allowed_providers`).
  - Added catalog validation (HTTP 400) on `PUT /api/agents` and `PUT /api/role-routing` when `agent_catalog` is supplied.
  - Added `DELETE /api/agents/{agent_id}` (200 deleted, 404 unknown, 422 still referenced by role routing).
  - Wired optional YAML catalog loading from `AGENT_WORKFLOW_CONFIG` / `CONTROLLER_CONFIG_PATH` in `web_api/server.py`.
- **Web Admin UI (`frontend/src/api/client.ts`, `types/api.ts`, `components/AgentsRoutingView.tsx`)**: catalog-backed agent dropdown, orphan warning badge, and Remove button calling `DELETE /api/agents/{agent_id}`.
- **MCP (`src/agent_workflow/interfaces/mcp/tools.py`)**: fail-fast check in `create_task` and `update_task` rejecting unknown `phase_assignments` agent IDs with a clear error listing valid agents.
- **Tests**: updated/added unit tests in `test_dynamic_config.py`, `test_mcp_task_backlog.py`, and `test_web_api.py` (including `DELETE /api/agents/{agent_id}` coverage for orphan/missing/referenced cases).

## Verification

- `ruff check` and `ruff format --check` on all 11 changed Python files: clean.
- Scoped `pytest` (`test_dynamic_config.py`, `test_dynamic_dispatch_resolution.py`, `test_mcp_task_backlog.py`, `test_web_api.py`): executed (see PR body for exact count).
- Host `frontend/` does not have `node_modules` installed (`tsc` not found); frontend `typecheck`/`build` previously passed inside worker container and will run in GitHub CI.

## Note

Direct Owner-approved rescue + manual completion by TL; no independent bot self-review claimed. Owner merges after required CI.
