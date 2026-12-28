# SH-CFG-2 handoff

## Changes

- Updated `src/agent_workflow/domain/runtime/dynamic_config.py` to prefer an enabled `dev.code` role-routed agent when it supports a model in the selected tier. If that agent cannot satisfy the tier, selection falls back to tier model preference and then the existing role-routing fallback.
- This preserves DB routing intent for valid tier-compatible coders and allows the routed cross-provider reviewer to remain the reviewer in Standard assignments. Explicit task phase overrides and strict-tier cross-provider enforcement remain in the authorization snapshot path.

## Acceptance coverage

- Addresses the reported Standard-tier routing failures in create and update authorization: `agy-dev` is selected through the configured `dev.code` route, and `codex-review` remains the cross-provider reviewer.
- No changes to task persistence, authorization contracts, or model catalog behavior.

## Verification

- Attempted the allowed unit test targets with `pytest -q ...`; the container has no `pytest` executable (`pytest: not found`).
- Attempted `python3 -m pytest`; Python reports `No module named pytest`.
- Ruff is not installed in the container, and Python pip is unavailable, so test and Ruff execution could not be completed here. Controller scoped verification remains necessary.

---
## Controller Verification
- Worker handoff SHA: f539d4fc486f31919d0ea1c5fe23255f91e89a18
- Branch: task/SH-CFG-2
- Tests: python -m pytest -q -- tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py: exit 0 in credential-free network-disabled test container
