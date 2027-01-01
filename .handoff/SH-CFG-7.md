# SH-CFG-7 handoff

## Changes and acceptance coverage

- `src/agent_workflow/domain/runtime/dynamic_config.py`: collect enabled, role-compatible, catalog-compatible candidates for both phases; discard coders without a reviewer in a different quota bucket before selection. Every routing tier rejects same-bucket pairs with `BusinessRuleError`, while strict routing permits Claude/Gemini on the same agy/google provider.
- Rotate deterministically across all viable active routes (`priority < 50`) using the existing task rotation key hash. Only use fallback routes (`priority >= 50`) when no viable active route remains for that phase; retain lowest-priority ordering within fallback. With no rotation key, choose the first route in stable priority order.
- `tests/unit/infrastructure/runtime/test_dynamic_config.py`: cover same-bucket rejection across fast/standard/strict even with different providers, strict Claude/Gemini in both directions, backtracking to active and fallback coders with Claude disabled, deterministic active rotation at priorities 10/49, fallback at 50 for both phases, and input-order independence. Update the former strict provider-only expectation.
- `tests/unit/application/task/test_create_task.py`: update three error expectations for earlier resolver rejection (no cross-bucket pair or no enabled reviewer); allow either valid active coder/reviewer direction while retaining role and cross-provider assertions in the role-regression test.

## Verification

- PASS: `/opt/testenv/bin/pytest -q tests/unit/infrastructure/runtime/test_dynamic_config.py` — 63 passed in 23.69s, no skips.
- PASS: `/opt/testenv/bin/pytest -q tests/unit/application/task/test_create_task.py` — 21 passed in 265.51s, no skips. Initial run: 20 passed, 1 failed in 179.70s because the role-regression test assumed priority 10 always wins; corrected that obsolete assertion to check role-compatible active choices and cross-provider review.
- PASS: `/opt/testenv/bin/ruff check src/agent_workflow/domain/runtime/dynamic_config.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/application/task/test_create_task.py`.
- PASS: `/opt/testenv/bin/ruff format --check src/agent_workflow/domain/runtime/dynamic_config.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/application/task/test_create_task.py` — 3 files already formatted. An initial check reported formatting differences; `/opt/testenv/bin/ruff format` corrected the two affected files before the passing check.
- NOT VERIFIED: remote CI and tested HEAD SHA; this container has no `.git`. Payload base SHA: `cd87efee8a6200cfa780c08ac79272d72d6baefb`.
- N/A: DB migrations, PostgreSQL/Docker tests, commit/push/PR. No protected source paths modified.

## Integration limitation

The existing `snapshot_authorized_phase_assignments()` in `application/task/use_cases/create_task.py` still performs a strict-tier provider-only post-check and explicit-override handling. That source file is outside `allowed_write_paths`; it was inspected but not edited. Thus the requested domain resolver supports strict same-provider cross-bucket pairs, but that application authorization path may still reject or replace them. Explicit overrides also retain the existing application policy. Controller/TL should track this separately if end-to-end authorization behavior must change.

---
## Controller Verification
- Worker handoff SHA: cd87efee8a6200cfa780c08ac79272d72d6baefb
- Branch: task/SH-CFG-7
- Tests: python -m pytest -q -- tests/integration/postgres/test_pg_ci_state.py tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py tests/unit/application/test_suggest_write_paths.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/runtime/test_dynamic_dispatch_resolution.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py tests/unit/interfaces/web_api/test_web_api.py: exit 0 in credential-free network-disabled test container
