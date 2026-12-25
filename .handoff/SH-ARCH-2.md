# SH-ARCH-2 Handoff

## Changes

- Added `docker/control-plane.Dockerfile` with a shared base and `admin-api`, `mcp`, and `webhook` targets. It copies the required top-level modules and package directories explicitly, omitting `src/agent_workflow/workers/`. Admin API and webhook install `[postgres]`; MCP installs `[mcp,postgres]`. Existing UIDs, commands, ports, and HOME values are retained.
- Updated `compose.yaml` and `compose.admin.yaml` to use the corresponding target.
- Added an AST guard for `src/agent_workflow/contracts/github_app_credentials.py` rejecting calls named `read_bytes`, `read_text`, `open`, `token`, `api`, or `request_json`.

## Acceptance criteria

- AC1: Implemented with explicit package copies excluding the workers directory.
- AC2: Implemented in the three Compose service build definitions; service runtime settings were not changed.
- AC3: Implemented in `tests/test_architecture_policy.py`.
- AC4: NOT VERIFIED. Controller scoped `verify_fast` and remote CI results are outside this worker's execution; no PR HEAD or CI evidence was supplied.

## Verification

- `python -m pytest -q tests/test_architecture_policy.py::test_contract_github_app_credentials_never_reads_credential_files` — NOT RUN: `python` is unavailable.
- `python3 -m pytest -q tests/test_architecture_policy.py::test_contract_github_app_credentials_never_reads_credential_files` — NOT RUN: pytest is not installed (`No module named pytest`).
- `python3 -m py_compile tests/test_architecture_policy.py` — PASS.
- Ruff and Docker Compose validation — NOT VERIFIED: executables are unavailable in this container.

---
## Controller Verification
- Worker handoff SHA: 4ed60dc5e22dc4a41a96ee1872fdb093ccf669ff
- Branch: task/SH-ARCH-2
- Tests: python -m pytest -q -- tests/test_architecture_policy.py: exit 0 in credential-free network-disabled test container
