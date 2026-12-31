# SH-MCP-4 handoff

Implemented in this round:
- Added `interfaces/mcp/telemetry.py` with payload-free JSON call records and in-process Prometheus counters/histograms/schema gauge.
- Registered MCP tools through telemetry wrappers and exposed accumulated metrics at `/metrics`.
- Added the `WFC_ENABLE_LEGACY_MCP_TOOLS` default-off gate for manual review/handoff tools, `tl_github_comment_review`, and legacy Notion tools.
- Added a bounded `get_task_snapshot` entrypoint returning the full task contract and optional diagnostic/review/PR fields.

Acceptance criteria coverage is partial. The snapshot currently returns placeholders for dispatch, events, log tail, review result, findings, and PR number because the available MCP task reader/provider does not expose those sources; these fields need a scoped composition/provider extension before the composite snapshot AC is met. Telemetry's previous-tool field is not populated because a stable MCP session identifier is not currently available through the wrapper context.

Retry round 1 follow-up:
- Updated legacy-surface test setup to opt into `WFC_ENABLE_LEGACY_MCP_TOOLS` where those tests exercise compatibility tools, and preserved an explicit default-off check (including `tl_github_comment_review`).
- Updated the MCP server-without-PostgreSQL-extra check to assert that normal tools remain available while default-off legacy tools are absent.
- Added `get_task_snapshot` to the opt-in tool contract fixture.

Verification:
- `python3 -m compileall -q src/agent_workflow/interfaces/mcp tests/unit/interfaces/test_mcp_workflow_tools.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_techlead_integrations.py tests/unit/infrastructure/test_agent_workflow.py` — PASS.
- Targeted pytest rerun — NOT VERIFIED: `/usr/bin/python3` has no `pytest` module; the `pytest` executable is also unavailable in this worker container.
- Ruff check/format — NOT VERIFIED: `ruff` is unavailable in the worker container.
- Existing snapshot response still has placeholder values for dispatch, events, log tail, review result, findings and PR number; the complete snapshot acceptance criterion remains unresolved. `prev_tool_same_session` is not emitted because the MCP wrapper context does not currently provide a stable session identifier.

Retry round 2:
- Controller retry summary: `invalid scoped test request`; no pytest failure node or traceback was supplied, so there is no code-level failure to reproduce or minimally correct from this result.
- Local test execution remains unavailable: `python3 -m pytest --version` reports `No module named pytest` and `pytest` is not on PATH. No tests were run in this round.
- No source or test files were changed in this retry because the report did not identify a failing assertion or implementation path. Prior unresolved snapshot and session-correlation limitations remain unresolved.

Retry round 3:
- Fixed telemetry context discovery: FastMCP's `Context.request_context` property can raise when a direct tool call runs outside an active request. The wrapper now treats unavailable request context as absent and proceeds with generated request ID / `unknown` actor fields, allowing the handler to run.
- `python3 -m compileall -q src/agent_workflow/interfaces/mcp/telemetry.py` — PASS.
- `python3 -m pytest -q tests/unit/interfaces/test_mcp_workflow_tools.py tests/unit/interfaces/mcp/test_mcp_telemetry.py` — NOT VERIFIED: `/usr/bin/python3` has no `pytest` module; `pytest` is unavailable on PATH.
- Ruff check/format — NOT VERIFIED: `ruff` is unavailable on PATH.
- The controller-reported suite also included failures in unrelated application tests; they were not reproducible in this worker because pytest is unavailable. Snapshot data-source and session-correlation gaps recorded above remain unresolved.

Retry round 4:
- Controller result: `invalid scoped test request`; the scoped runner rejected the request before pytest and supplied no invalid target, assertion, or traceback. There is no test failure identified for a code-level correction in this retry.
- `python3 -m pytest --version` — NOT VERIFIED: pytest is not installed (`No module named pytest`). `ruff --version` — NOT VERIFIED: Ruff is not installed.
- No source or test files were changed in this retry. Previously recorded snapshot data-source and session-correlation gaps remain unresolved.
