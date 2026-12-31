# Handoff — SH-DOC-1

## Summary

Slimmed `docs/roles/tech-lead.md` from 165 lines to 66 lines (~60% reduction), removed deprecated Commander/manual-desktop dispatch protocols, extracted the current 4-step manual fallback workflow and SH-CFG-3 `routing_matrix` / `error_code` guidance into `docs/guides/manual-development-fallback.md`, and cataloged the new guide in `docs/INDEX.md`.

## Changed Files

- `docs/guides/manual-development-fallback.md` (created, 56 lines)
- `docs/roles/tech-lead.md` (modified, 165 -> 66 lines)
- `docs/INDEX.md` (modified, +1 row referencing `docs/guides/manual-development-fallback.md`)
- `.handoff/SH-DOC-1.md` (created)

## Acceptance Criteria Coverage

1. **4-step manual fallback guide (`docs/guides/manual-development-fallback.md`):** Documented ONLY the current 4-step workflow: (1) TL concise English task prompt (repo, base, branch, scope, AC, verification), (2) Owner copies prompt to Coder (`agy` or `codex`), (3) Coder works in isolated worktree, verifies locally, opens one Draft PR with green CI, (4) Owner requests independent exact-HEAD TL review (`wf-teamlead[bot]`), then Owner alone merges and marks `MERGED`.
2. **Removed deprecated sections:** Removed `COMMANDER_REMOTE`, `MANUAL_CODEX_DESKTOP`, and all Commander dispatch/resume protocol sections from `docs/roles/tech-lead.md` and omitted them from `docs/guides/manual-development-fallback.md`.
3. **Updated model/tier, `routing_matrix`, and `error_code` guidance:** Added current models (`gemini-helium`, `gemini-4-neon`, `gemini-4-hydrogen`, `claude-sonnet-5-5`, `claude-opus-5-5`, `gpt-6-luna`), SH-CFG-3 PostgreSQL `routing_matrix` rules (`worker_profile`, `task_tier`, `priority`, `quota_bucket` separation `gemini`/`claude`/`openai`, deterministic rotation by `task_id`, cross-provider `strict` review), and canonical `WorkflowErrorCode` (`agent_dispatches.error_code`) diagnostics.
4. **Slimmed `docs/roles/tech-lead.md` (66 lines):** Covers Authority & MCP tools, Cold-start, primary `--watch` workflow, `ESCALATED`/`BLOCKED` handling, Task Creation Checklist (including data-driven `routing_matrix` as runtime source of truth, always including `src/agent_workflow/infrastructure/database/session_factory.py` + `tests/integration/postgres/test_pg_connection.py` in `allowed_write_paths` for Alembic migrations, and post-merge `alembic upgrade head`), exact-HEAD review & 7 design patterns, and links to `docs/guides/manual-development-fallback.md` and `docs/tech-lead-review-policy.md`.
5. **`docs/INDEX.md` & link verification:** Added `docs/guides/manual-development-fallback.md` under Reference guides and verified zero broken relative links.

## Verification

- **Line counts (`wc -l docs/roles/tech-lead.md docs/guides/manual-development-fallback.md`):** PASS — `docs/roles/tech-lead.md`: 66 lines; `docs/guides/manual-development-fallback.md`: 56 lines.
- **Relative link & deprecated term check (`python3` link resolver + `grep -nE "COMMANDER_REMOTE|MANUAL_CODEX_DESKTOP|codex_dispatch"`):** PASS — 73 relative links checked across `docs/roles/tech-lead.md`, `docs/guides/manual-development-fallback.md`, and `docs/INDEX.md` (0 broken); 0 deprecated Commander terms found.
- **Scoped `pytest` / Ruff:** N/A — docs-only task with no Python source or test files in `allowed_write_paths`.

---
## Controller Verification
- Worker handoff SHA: 503812e9cb82372622a9120d6db6c139a02c01b6
- Branch: codex/sh-doc-1
- Tests: python -m pytest -q -- tests/policy/test_architecture_boundary.py: exit 0 in credential-free network-disabled test container
