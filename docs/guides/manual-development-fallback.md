# Manual Development Fallback Guide

Use this fallback **only** when the Owner or Tech Lead explicitly assigns a task for manual execution outside the autonomous Host Controller (`--watch`). Follow [AGENTS.md](../../AGENTS.md), [Tech Lead instructions](../roles/tech-lead.md), [Coder instructions](../roles/coder.md), and the [Manual Tech Lead review policy](../tech-lead-review-policy.md).

## 1. Current 4-Step Manual Fallback Workflow

1. **Tech Lead outputs a concise English task prompt**
   - Include only the essential execution contract: target **repository**, exact **base** (`main` or pinned SHA), task **branch**, explicit **scope** (`allowed_write_paths` and protected/HIGH boundaries), observable **Acceptance Criteria (AC)**, and required local **verification** commands.
   - Keep the authoritative task contract and approval record in the PostgreSQL Task DB (via Auth0 CIMD MCP).

2. **Owner copies the prompt to a Coder (`agy` or `codex`)**
   - The Owner pastes the approved English task prompt directly into the chosen Coder runtime (`agy` or `codex`).
   - No silent scope expansion, credential sharing, or unapproved route substitution.

3. **Coder works in an isolated worktree, verifies locally, and opens one Draft PR with green CI**
   - Create an isolated Git worktree on the assigned branch per [Local worktrees](local-worktrees.md) and implement strictly within authorized scope.
   - Run scoped local verification (`pytest` on affected unit/policy tests, Ruff lint/format on changed Python files) before publishing.
   - Open **one Draft PR** using the [PR handoff template](../templates/handoff.md) and wait for required hosted `pull_request` CI checks to turn green on the exact PR `HEAD`.

4. **Owner asks Tech Lead for independent exact-HEAD review (`wf-teamlead[bot]`), then Owner merges**
   - Tech Lead verifies the current PR `HEAD` with `tl_github_get_pr`, reviews the full diff, AC coverage, and green CI using the [review checklist](../templates/tl-review-checklist.md) and [review policy](../tech-lead-review-policy.md), and submits a native `APPROVE` or `REQUEST_CHANGES` review via `tl_github_submit_review` (authenticated as `wf-teamlead[bot]`).
   - Enforce the two-round review limit (Round 1 `CHANGES_REQUESTED` -> Coder fixes on the same PR -> Round 2 review; Round 2 failure -> `ESCALATED`).
   - **Owner alone merges** the approved PR and marks the task `MERGED` (and runs `alembic upgrade head` if the PR added a migration).

## 2. Model, Tier & Data-Driven Routing Guidance

Autonomous execution uses the PostgreSQL **`routing_matrix`** table (SH-CFG-3) as the live runtime source of truth (editable via Web Admin UI `Agents & Routing`). When selecting a manual Coder model or diagnosing autonomous routing, follow the same tier and isolation principles:

### Current Models & Tiers

| Tier | Typical Scope | Seeded / Current Models (`backend-py` reference) |
| --- | --- | --- |
| `fast` | Docs, small mechanical updates, established-pattern tests | Dev: `gemini-4-hydrogen` (`medium`), `gemini-helium` (`medium`) · Review: `gpt-6-luna` (`medium`), `gemini-4-neon` (`medium`) |
| `standard` | Bounded features, bug fixes, adapters, focused refactors | Dev: `gpt-6-luna` (`high`), `gemini-4-hydrogen` (`medium`) · Review: `gemini-4-neon` (`medium`), `gpt-6-luna` (`high`) |
| `strict` | High-risk, protected paths, security, schema/transactions, complex architecture | Dev: `gemini-4-neon` (`medium`), `claude-opus-5-5` (`medium`), `gpt-6-luna` (`high`) · Review: `claude-opus-5-5` (`medium`), `gemini-4-neon` (`medium`), `gpt-6-luna` (`high`) |

> Note: `claude-sonnet-5-5` is also available for balanced Anthropic workloads when enabled in `agents` / `routing_matrix`. Task risk (`low` / `medium` / `high`) governs approval gates independently of model choice; never weaken verification for cost.

### `routing_matrix` Rules (SH-CFG-3)

- **Key & precedence:** Rows are keyed by `(role, phase, worker_profile, task_tier, preferred_model)` and ordered by ascending `priority` (lower integer = higher precedence).
- **Quota bucket separation:** Each row declares a `quota_bucket` (`gemini`, `claude`, or `openai`). Candidate selection prefers a reviewer in a distinct `quota_bucket` from the coder to avoid quota contention.
- **Deterministic rotation:** When multiple enabled candidates tie on best quota rank and `priority`, selection rotates deterministically by `task_id` (SHA-256 hash of `task_id:role:phase:tier`).
- **Cross-provider strict review:** For `strict` tier tasks, `reviewer.review` **must** run on a different provider than `dev.code`; dispatch fails closed if no cross-provider reviewer is enabled.

## 3. `error_code` Diagnostics (When Falling Back from `--watch`)

Before switching a failed autonomous task to manual fallback, inspect `agent_dispatches.error_code` (defined in `src/agent_workflow/contracts/error_codes.py`) to pinpoint the root cause:

| Category | Canonical `error_code` | Typical Action |
| --- | --- | --- |
| Test / CI | `LOCAL_TEST_RETRY_EXHAUSTED`, `CI_REPAIR_LIMIT_EXCEEDED` | Inspect failing test/CI logs; fix defect or widen scope if missing a required test target. |
| Runtime | `WORKER_TIMEOUT`, `WORKER_RECEIPT_INVALID`, `ORPHAN_DISPATCH_EXPIRED` | Check container logs/scope size; reconcile any partial remote state before retrying or falling back. |
| Scope / Policy | `PROTECTED_PATH_DENIED`, `HANDOFF_ONLY_OUTPUT`, `NO_CODE_CHANGES_IN_CORRECTIVE_ROUND` | Verify `allowed_write_paths`, protected approvals, and actionable review instructions. |
| Git / Publish | `PREPARE_GIT_FAILED`, `PUBLISH_TRANSIENT_FAILED` | Reconcile branch/PR state on GitHub first; never blind-replay ambiguous publishes. |
| Config / Review | `DYNAMIC_AGENT_UNKNOWN`, `PRE_LAUNCH_CONFIG_ERROR`, `REVIEW_ROUNDS_EXHAUSTED`, `UNKNOWN_ERROR` | Fix agent/`routing_matrix` config or perform manual exact-HEAD TL adjudication on exhausted rounds. |
