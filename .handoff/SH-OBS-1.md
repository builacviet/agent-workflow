# SH-OBS-1 handoff

Changed files:
- `src/agent_workflow/infrastructure/review/docker_reviewer.py`: add a deterministic `--name` using `my-wfc-review-<task-slug>-r<round>-<identity-hash>`. Sanitize to lowercase `[a-z0-9._-]`, preserve an alphanumeric prefix, and bound the complete name to 128 characters. The 32-character SHA-256 suffix covers the original task ID, round and attempt ID, distinguishing retries and normalized/truncated task IDs.
- `tests/unit/infrastructure/test_tl_reviewer_runtime.py`: assert the flag during execution; cover determinism, round/retry separation, unsafe/Unicode/long IDs and normalization/truncation collisions.
- `.handoff/SH-OBS-1.md`: record implementation and verification.

AC coverage: PASS for deterministic naming, sanitization, bounded length and focused regression coverage. No DB migrations or protected-path edits. Same identity intentionally produces the same name; retries with a new attempt ID produce different names.

Verification:
- PASS: `/opt/testenv/bin/python -m pytest -q tests/unit/infrastructure/test_tl_reviewer_runtime.py` — 35 passed in 3.36s.
- PASS: `/opt/testenv/bin/python -m ruff check src/agent_workflow/infrastructure/review/docker_reviewer.py tests/unit/infrastructure/test_tl_reviewer_runtime.py` — all checks passed.
- PASS: `/opt/testenv/bin/python -m ruff format --check src/agent_workflow/infrastructure/review/docker_reviewer.py tests/unit/infrastructure/test_tl_reviewer_runtime.py` — 2 files already formatted (after running Ruff format on those files).
- Initial `python -m ruff format ...` and `python -m pytest ...` invocations could not start because `python` is absent from PATH; reran successfully with the existing `/opt/testenv/bin/python` environment.
- NOT VERIFIED: required remote pull_request CI, live Docker behavior and final PR HEAD SHA. Controller owns these checks and publication. No repository-wide pytest, PostgreSQL or Docker e2e tests ran.
- Tested working files in the credential-free container; payload base SHA: `1903a9b51c1398126e7e6a476bb994b56986d54f`. No `.git` is available to resolve a tested HEAD SHA.

---
## Controller Verification
- Worker handoff SHA: 1903a9b51c1398126e7e6a476bb994b56986d54f
- Branch: task/SH-OBS-1
- Tests: python -m pytest -q -- tests/integration/postgres/test_pg_worker_wiring.py tests/policy/test_architecture_boundary.py tests/policy/test_prompt_instruction_injection.py tests/unit/application/runtime/test_phase_telemetry.py tests/unit/application/test_agent_runtime_wire.py tests/unit/application/test_runtime_budget.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/test_agy_plugin.py tests/unit/infrastructure/test_device_auth.py tests/unit/infrastructure/test_gemini_plugin.py tests/unit/infrastructure/test_tl_reviewer_runtime.py tests/unit/infrastructure/test_worker_images.py tests/unit/infrastructure/test_worker_presence.py tests/unit/observability/test_error_logging_and_container_diagnostics.py tests/unit/workers/test_trusted_git_cache.py: exit 0 in credential-free network-disabled test container
