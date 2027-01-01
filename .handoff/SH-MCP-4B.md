# SH-MCP-4B handoff

Implementation complete within the authorized paths. No Git operations, DB migrations, protected-file edits, live PostgreSQL/Docker tests, or live GitHub calls were performed.

## Changes and AC coverage

- Added shared Infrastructure `database/readers/task_snapshot_reader.py`: immutable task/detail, dispatch, CI, event and lifecycle projections; latest five dispatches with redacted detail; latest twenty task-filtered events; persisted error-code precedence over the existing detail classifier; persisted metadata/state validation.
- Added a snapshot-specific review context reader in the same module and wired it through `GetReviewContextUseCase` and `GetReviewResultUseCase`. Unlike the existing review-eligibility reader, this projection supports DRAFT, including reopened tasks with review history. Review summary includes verdict, escalation reason, findings and prior resolutions, with diagnostic text redacted.
- Added shared Infrastructure `logging/task_log_reader.py`: bounded redacted Loki/JSONL results and per-read source reporting; lifecycle start minus five minutes; active end at now and blocked/terminal end capped at updated_at plus five minutes; task line pre-filter before JSON parsing; nanosecond cursors and forward incremental polling; bounded JSONL result storage and fallback for unavailable/malformed Loki responses.
- Updated `composition/postgres_mcp.py`, `composition/mcp_deps.py`, `interfaces/mcp/server.py` and `interfaces/mcp/tools.py`: real snapshot provider, full existing task contract, populated dispatch/CI/events/review/log fields, strict bounded log_tail, include flags, and optional live PR metadata via the existing GitHub read use case. Synchronous snapshot reads run in a thread.
- Updated `composition/web_api_deps.py` and `interfaces/web_api/schemas.py`: shared task reader enriches GET task detail without removing existing fields; compatibility imports for existing DTO consumers remain available. Log polling reads only the task lifecycle row.
- Updated `interfaces/web_api/app.py` and `interfaces/web_api/sse.py`: synchronous log reads run through asyncio.to_thread, including stream preflight; SSE advances by timestamp rather than list length and keeps the existing SSE wire format.
- Extended three authorized unit-test files: `tests/unit/interfaces/test_mcp_task_backlog.py`, `tests/unit/interfaces/web_api/test_web_api.py`, and `tests/unit/infrastructure/logging/test_structured_logger.py`. Coverage includes DRAFT/BLOCKED/ESCALATED tasks, PRE_PUBLISH_BLOCKED dispatches, review findings/resolutions, optional PR metadata, include flags, invalid IDs/metadata/states, redaction, bounded SQL queries, Loki windows/filter/cursor, JSONL fallback and off-event-loop execution.

## Verification

Tested working files based on supplied base SHA `71250d75c6245887c0253351a96e73faa745b056`; no current commit SHA exists in this credential-free, Git-free container.

- PASS: `/opt/testenv/bin/pytest -q tests/unit/interfaces/test_mcp_task_backlog.py -k snapshot` — 22 passed, 9 deselected.
- PASS: `/opt/testenv/bin/pytest -q tests/unit/infrastructure/logging/test_structured_logger.py tests/unit/interfaces/web_api/test_web_api.py` — 59 passed; one existing Starlette/httpx deprecation warning.
- PASS: Ruff lint and format checks below — all checks passed; 13 files already formatted.
- NOT VERIFIED: remaining nine existing MCP backlog cases. Initial command `/opt/testenv/bin/pytest -q tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/infrastructure/logging/test_structured_logger.py` was interrupted after 1 failure and 3 passes: existing AppConfig durable-state validation rejected the isolated container's state directory (`WFC_SANDBOX_STATE_DIR must be a safe, durable local directory`). New snapshot tests inject their scoped provider and all pass without weakening runtime validation.
- NOT VERIFIED: Controller scoped PostgreSQL integration verification, full remote pull_request CI and live Loki/GitHub connectivity. These remain Controller responsibilities.

Exact Ruff commands:

```sh
/opt/testenv/bin/ruff check src/agent_workflow/infrastructure/database/readers/task_snapshot_reader.py src/agent_workflow/infrastructure/logging/task_log_reader.py src/agent_workflow/composition/postgres_mcp.py src/agent_workflow/composition/mcp_deps.py src/agent_workflow/composition/web_api_deps.py src/agent_workflow/interfaces/mcp/tools.py src/agent_workflow/interfaces/mcp/server.py src/agent_workflow/interfaces/web_api/app.py src/agent_workflow/interfaces/web_api/sse.py src/agent_workflow/interfaces/web_api/schemas.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/web_api/test_web_api.py tests/unit/infrastructure/logging/test_structured_logger.py
/opt/testenv/bin/ruff format --check src/agent_workflow/infrastructure/database/readers/task_snapshot_reader.py src/agent_workflow/infrastructure/logging/task_log_reader.py src/agent_workflow/composition/postgres_mcp.py src/agent_workflow/composition/mcp_deps.py src/agent_workflow/composition/web_api_deps.py src/agent_workflow/interfaces/mcp/tools.py src/agent_workflow/interfaces/mcp/server.py src/agent_workflow/interfaces/web_api/app.py src/agent_workflow/interfaces/web_api/sse.py src/agent_workflow/interfaces/web_api/schemas.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/web_api/test_web_api.py tests/unit/infrastructure/logging/test_structured_logger.py
```

## Runtime configuration

MCP can optionally receive `LOKI_URL` and a read-only controller log mount in `compose.yaml`. `CONTROLLER_LOG_PATH` defaults to `/var/log/agent-workflow/logs/controller.jsonl`. Neither service configuration nor compose.yaml was edited because they are outside allowed_write_paths. Without either source, snapshots report `log_source: unavailable`. Live PR enrichment additionally needs the existing Tech Lead GitHub configuration and is requested only with include_pr=true and a persisted CI PR number.

---
## Controller Verification
- Worker handoff SHA: 71250d75c6245887c0253351a96e73faa745b056
- Branch: task/SH-MCP-4B
- Tests: python -m pytest -q -- tests/integration/postgres/test_pg_ci_state.py tests/integration/postgres/test_pg_workflow_adapter.py tests/policy/test_ci_gate_policy.py tests/unit/application/dispatch/test_auto_resolve_base_sha.py tests/unit/application/task/test_get_task.py tests/unit/application/test_suggest_write_paths.py tests/unit/contracts/test_error_codes.py tests/unit/infrastructure/logging/test_structured_logger.py tests/unit/infrastructure/test_agent_workflow.py tests/unit/infrastructure/test_auth0_oauth.py tests/unit/interfaces/mcp/test_mcp_metrics.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/test_mcp_techlead_integrations.py tests/unit/interfaces/test_mcp_workflow_tools.py tests/unit/interfaces/web_api/test_web_api.py tests/unit/interfaces/web_api/test_web_api_phases.py: exit 0 in credential-free network-disabled test container
