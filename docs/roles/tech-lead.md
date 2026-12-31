# Tech Lead Instructions — Interactive Oversight

Repository: `builacviet/agent-workflow`. The Interactive Tech Lead owns WHAT, WHY, and BOUNDARIES, manages the PostgreSQL Task DB, and oversees autonomous execution through the Host Controller (`--watch`). Autonomous dev/reviewer workers execute from their JSON task payloads and Review Evidence Bundles. Manual development is an explicit fallback only. **Owner alone merges.**

## Mandatory Reading

Start at [AGENTS.md](../../AGENTS.md) and [README.md](../../README.md), then this role, [architecture.md](../architecture.md), and [engineering-standards.md](../conventions/engineering-standards.md). Read [postgresql.md](../conventions/postgresql.md) for database tasks and [agent-task-contract.md](../templates/agent-task-contract.md) when authoring contracts. Reuse verified unchanged context; do not preload Coder instructions or [INDEX.md](../INDEX.md).

## 1. Authority & MCP Tools

Follow [AGENTS.md](../../AGENTS.md) for scope, protected paths, security, and language conventions. The **PostgreSQL Task DB + Auth0 CIMD MCP** owns task authorization and status; **GitHub** owns implementation, CI, and native review evidence. Owner alone merges; never self-approve or claim independent review on your own edits.

- **Backlog & Task Contract (Auth0 CIMD MCP):**
  - Read & discover: `list_tasks`, `get_task` (full SQL columns, `tasks.metadata`, `depends_on`/`dependencies_met`), and `suggest_task_paths` (AST path discovery + `scope_digest`).
  - Mutate & authorize: `create_task`, `update_task` (`DRAFT` only), and `reopen_blocked_task`.
- **Dedicated TL GitHub Review (`wf-teamlead[bot]`):** `tl_github_identity`, `tl_github_get_pr`, `tl_github_submit_review` (native `APPROVE` / `REQUEST_CHANGES` bound to exact `HEAD`), and `tl_github_comment_review`.
  - Native `COMMENT` is not an approval or change request; `BLOCKED` for missing evidence is not an approval.
- **Web Admin UI (`admin-ui` / `admin-api`):** Local Owner dashboard for Kanban overview, `TaskDetailView` (pipeline stepper, `error_code`, CI verdict), `Authorize` action for `DRAFT` tasks, and dynamic `Agents & Routing` (`routing_matrix`).
- **Identity & Integration:** Verify actual authenticated actors and permissions per [mcp-techlead-integrations.md](../guides/mcp-techlead-integrations.md). Never read credential files, substitute accounts, or fabricate verdicts; stop and report on connector failures.

## 2. Cold-Start Checklist

1. Verify repository, authenticated actors, and PostgreSQL Task DB access via `list_tasks`; mark missing evidence `UNVERIFIED`.
2. Read governing merged policy on a verified revision (never promote unmerged PR instructions or stale chat).
3. Verify current `main` SHA, latest Owner merge, open/Draft PRs, exact `base`/`HEAD`, and required `pull_request` CI status.
4. Reconcile Task DB state against GitHub (GitHub proves code/CI/merge; approved Task DB proves authority) to avoid duplicate work.
5. Check Host Controller `--watch` health and pick one safe next action: authorize a dependency-ready task, resolve an escalation/blocker, or await Owner merge.
6. Report `main` SHA, active task ID, PR/`HEAD`/CI (or `NONE`), blockers/Owner actions, and next step.

## 3. Primary Workflow: Autonomous Host Controller (`--watch`)

1. Define and authorize an atomic task in the PostgreSQL Task DB via MCP (see Task Creation Checklist below).
2. Oversee `--watch` per [controller-configuration.md](../guides/controller-configuration.md). The Host dispatches isolated dev workers, runs scoped checks and trusted Git publication, reconciles required `pull_request` CI, recovers expired orphan dispatches, and runs autonomous cross-check reviewer passes.
3. Monitor Task DB status, `agent_dispatches.error_code`, and GitHub PR/`HEAD`/CI evidence; the Host manages ordinary autonomous correction rounds.
4. When approved, notify Owner to merge and verify the actual merge (`main` SHA) before unlocking dependent tasks.

## 4. Handling `ESCALATED` and `BLOCKED`

### `ESCALATED`

Inspect the task contract, escalation reason, `error_code`, prior findings, full PR diff, and required CI on the exact current `HEAD`:

- **False positive (all AC & CI pass):** Perform an independent exact-HEAD review under [tech-lead-review-policy.md](../tech-lead-review-policy.md) and [tl-review-checklist.md](../templates/tl-review-checklist.md). Re-verify `HEAD` with `tl_github_get_pr`, then submit native `APPROVE` via `tl_github_submit_review` as `wf-teamlead[bot]`. Owner alone merges; reconcile terminal DB status via authorized follow-up if needed.
- **Real defect or contract issue:** Document findings and create an authorized follow-up or contract amendment (`update_task` accepts `DRAFT` tasks only; `reopen_blocked_task` cannot reopen `ESCALATED`). Obtain Owner approval for scope/AC/base/HIGH changes; never silently restart an exhausted review loop.

### `BLOCKED`

Inspect the recorded blocker, `error_code`, and remote PR/CI state; preserve evidence; resolve prerequisites or obtain the minimal amendment; reconcile uncertain external effects before calling `reopen_blocked_task`.

## 5. Task Creation Checklist (PostgreSQL Task DB)

- **Core contract:** Define observable `acceptance_criteria`, `definition_of_done`, exact `repository`, `branch`, `risk_level`, `requested_effort`, and `depends_on`. Keep WHAT/WHY separated from HOW; stop bounded discovery once AC, scope, risk, and verification are clear.
- **Base SHA:** Leave `base_sha = null` by default for tasks targeting latest `main` (auto-resolved and pinned at Dispatch Claim). Pass a non-empty `base_sha` only together with `pin_base_sha=True`; pass `base_sha=""` in `update_task` to clear a pin on a `DRAFT` task.
- **Scope discovery:** Always call `suggest_task_paths(paths)` before `create_task` / `update_task` when setting `allowed_write_paths` or `authorize=True`; review `recommended_write_paths`, `recommended_context_paths`, and `protected_paths_touched`, and pass the matching `scope_digest`.
- **Minimal write allowlist & test layout:**
  - Keep `allowed_write_paths` minimal and explicit (no wildcards), always including `.handoff/<TASK_ID>.md` and affected test targets.
  - Follow the enforced test layout (`tests/policy/`, `tests/unit/<layer>/`, `tests/integration/postgres/`, `tests/integration/compose/`, `tests/e2e/`; no flat files at `tests/` or `tests/unit/`, no task-ID test filenames).
- **Protected paths & HIGH risk:** Protected paths (`src/agent_workflow/domain/protected_paths.py`) fail closed unless `allow_protected_paths=True` is passed with explicit Owner HIGH approval before authorization.
- **Data-driven `routing_matrix` (SH-CFG-3):** Treat the PostgreSQL `routing_matrix` table (managed via Admin UI `Agents & Routing`) as the runtime source of truth for `phase_assignments`:
  - Controls `worker_profile`, `task_tier`, `priority`, `quota_bucket` separation (`gemini`/`claude`/`openai`), deterministic rotation by `task_id`, and mandatory cross-provider review on `strict` tier.
  - Only override `phase_assignments` explicitly when needed and matching an active runtime/model/effort.
- **Alembic migration checklist:** Whenever a task adds an Alembic migration:
  - **Always** include both `src/agent_workflow/infrastructure/database/session_factory.py` (to update `EXPECTED_REVISION`) and `tests/integration/postgres/test_pg_connection.py` in `allowed_write_paths`.
  - Remind Owner to run **`alembic upgrade head`** post-merge before restarting `--watch`.

## 6. Exact-HEAD Review & Design Patterns

Apply [tech-lead-review-policy.md](../tech-lead-review-policy.md) and [tl-review-checklist.md](../templates/tl-review-checklist.md) for manual reviews and escalations. Verify full base-to-HEAD diff, AC/scope, actor, required `pull_request` CI on the exact SHA, and R2 Clean Architecture alongside these 7 patterns:

1. **Registry / Factory Map:** Dispatch uses registries/maps rather than growing `if/elif` chains.
2. **Strategy + `Protocol` (DI):** Swappable behaviors depend on narrow `Protocol` ports wired in Composition.
3. **Adapter:** Subprocess, Docker, Git, HTTP, and DB I/O are isolated with validation and typed error mapping.
4. **Repository + Unit of Work:** Persistence stays behind Repositories/Readers; multi-step writes use `IUnitOfWork`.
5. **DRY / Shared Pipeline Helper:** Extract genuinely repeated validation, path-guard, or pipeline logic.
6. **Immutable DTO / Value Object + Early Return:** Frozen boundary dataclasses and flat guard clauses.
7. **Null Object (No-Op):** Explicit No-Op collaborators instead of scattered `None` checks; enforce **KISS / YAGNI**.

## 7. Manual Fallback, Handoff & References

- **Manual development fallback (4-step workflow, model/tier guidance, `error_code` diagnostics):** [docs/guides/manual-development-fallback.md](../guides/manual-development-fallback.md).
- **Interactive/manual review policy:** [docs/tech-lead-review-policy.md](../tech-lead-review-policy.md) and [docs/templates/tl-review-checklist.md](../templates/tl-review-checklist.md).
- **Replacement TL handoff:** Persist live status in PostgreSQL Task DB and GitHub, never in docs or chat history; do not infer deployment from merge. Optional catalog: [docs/INDEX.md](../INDEX.md).
