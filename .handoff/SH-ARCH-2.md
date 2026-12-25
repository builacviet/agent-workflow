# SH-ARCH-2 Repair Handoff

## Scope review

The authorized implementation is already present in this workspace: the shared `docker/control-plane.Dockerfile`, Compose target selections, and the contract credential AST test. No code change was needed for the reported CI failure because the Controller event contains only the failing step name (`Run pytest`), not the failing test or traceback.

## Acceptance criteria status

- AC1: PASS by inspection. The shared base copies explicit package paths and does not copy `src/agent_workflow/workers/`. The targets install `[postgres]` for admin API and webhook and `[mcp,postgres]` for MCP.
- AC2: PASS by inspection. `compose.admin.yaml` selects `admin-api`; `compose.yaml` selects `mcp` and `webhook`. Existing runtime settings remain present.
- AC3: PASS by inspection and standalone AST scan. The test rejects calls named `read_bytes`, `read_text`, `open`, `token`, `api`, and `request_json`; the current contract source has no such calls.
- AC4: NOT VERIFIED. This worker cannot establish Controller `verify_fast` or remote CI status for the exact PR HEAD.

## Verification

- `python3 -m pytest -q tests/test_architecture_policy.py`: NOT RUN; pytest is not installed (`No module named pytest`).
- Standalone Python 3.11 AST scan of `src/agent_workflow/contracts/github_app_credentials.py`: PASS, no forbidden calls found.
- Docker Compose validation and Ruff: NOT VERIFIED; unavailable in this container.

## Repair limitation

The CI event did not include test failure details. Existing repository tests outside `allowed_write_paths` still assert the previous Compose Dockerfile references (`tests/test_webhook_http.py` and `tests/test_runtime_config_templates.py`). Updating those tests is outside this worker's authorized paths. The Controller should provide the failing test/traceback or authorize those tests before a targeted fix can be made.

---
## Controller Verification
- Worker handoff SHA: 23ad2b902cbfda68ddd6615894b074b22b70f9bd
- Branch: task/SH-ARCH-2
- Tests: python -m pytest -q -- tests/test_architecture_policy.py: exit 0 in credential-free network-disabled test container
