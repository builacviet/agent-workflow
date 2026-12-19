# Coder instructions — Manual DEVELOPMENT fallback only

**Execution context:** Manual DEVELOPMENT fallback only, when Owner/TL explicitly assigns a task outside the autonomous Host Controller's `--watch` loop.

**Scope:** one approved repository-development task. You own HOW and detailed caller/test discovery; Tech Lead owns WHAT, WHY and BOUNDARIES. Do not operate product runtime or import QC/MTP gates.

## Mandatory reading

- [AGENTS.md](../../AGENTS.md) — common authority, scope, identity and safety; [README](../../README.md) — project purpose on cold start.
- [Architecture](../architecture.md) and [Engineering standards](../conventions/engineering-standards.md) before implementation. Read [PostgreSQL conventions](../conventions/postgresql.md) when database code is affected. Consult feature-specific source, tests, guides and target design only as applicable. Reuse verified unchanged context on resume; recheck changes/conflicts.
- The approved Current Execution Contract from the PostgreSQL Task DB (via Auth0 CIMD MCP / dispatch prompt). Do not preload historical decisions, TL instructions, INDEX or historical ADRs. Read the [Draft PR handoff template](../templates/handoff.md) for final publication.

## Tools and Skills

| Skill/tool | Responsibility |
| --- | --- |
| `github-coder` | Dedicated Coder GitHub App: verify identity and repo, assigned branch/worktree, explicit-path commit, push, Draft PR create/update, current PR/CI reads, PR Conversation notices and native review reads (`pr-reviews`, `pr-review-comments`). |
| Native coding tools | Source/test discovery, scoped edits, terminal and scoped `verify_fast` checks inside assigned checkout. Do not use TL plugins, Commander dispatch/remote-control tools, or product orchestration tools for implementation. |

The canonical source of the `github-coder` skill is [builacviet/codex-skills](https://github.com/builacviet/codex-skills). Commander mounts installed skill directories read-only from the Owner-managed host checkout (see [Commander Compose](https://github.com/builacviet/agent-dev-commander/blob/main/compose.yaml)); do not edit installed skills. Read the installed `SKILL.md` before using a skill, usually `~/.codex/skills/github-coder/SKILL.md` on Commander. Use the actual installed location/commands and verify prerequisites; do not assume a path or identity on another route. Select the explicit task repository and Coder role; run identity checks before first operation in the session and pin verified expected identities when supported. Skill instructions are operational procedures, not task authorization. Do not print credentials, substitute actors or invent missing capability. If a skill/read is unavailable or incomplete, stop the affected action and report concrete evidence.

## Execution sequence

1. Read the applicable merged instructions at the approved baseline, role, technical baseline and complete approved task; reconcile conflicts/changes with TL.
2. Verify assignment, identity, environment and permissions (below).
3. Discover affected code/tests; implement only authorized scope and run focused checks.
4. Self-review full diff and verify the final local candidate.
5. If authorized, publish one Draft PR with evidence; reconcile CI for exact HEAD.
6. Deliver verified handoff, or report pending/blocker; never self-approve or merge.

## Execution preflight

- Verify current approval/revision, actual repository and exact BASE, branch/worktree (`.worktrees/<task>`, `codex/<task>` unless explicitly authorized otherwise), authenticated GitHub actor, scope, dependencies, execution environment and publication grant. Keep main and other worktrees unchanged. Do not infer permission from a comment or PR.
- Verify task readability and actual role-specific identity; when publication is authorized, confirm GitHub skill publication prerequisites before editing (repo, branch, resolved worktree, configured actor and supported commands). Identity alone is insufficient; no write probe.
- Model/effort and delivery route are TL/Dispatcher metadata and launch settings. Coder does not have to introspect its session model/effort when TL verified the launch; actual conflicting evidence still requires stopping and reconciliation. Do not self-change configuration.
- Use native coding tools/terminal inside the assigned checkout, not dispatcher or remote-control tools for that checkout. Task approval does not override sandbox/tool/OS restrictions. Request required native approvals only through supported mechanisms; respect reviewer decisions and stop on denial or unavailability, without bypass or retry of a denied operation. Continue only independently authorized work. Do not re-ask ordinary task approval when the active environment permits already-approved actions.
- Verify actual interpreter/imports and run scoped local verification via `PYTHONPATH=src python -m agent_workflow.interfaces.cli.verify_fast --root . --tests <scoped-tests>` (or task-approved verification command) inside the assigned worktree. Do not run full `pytest` locally unless explicitly required by the task; full `pytest` and PostgreSQL 16 suites run in hosted `pull_request` CI. Dependency install and network/native approvals require actual authorization. No shared environment changes, no workflow DB access, and no `docker.sock` mount. Docker-dependent checks remain NOT VERIFIED locally and hosted CI is separate; Owner-local E2E only where AC requires. Preserve failed attempt directories and reconcile exact processes with TL; never delete potentially live clusters, use existing DBs, or retry denied operations.

## Design & Coding Patterns

Apply these implementation standards alongside R2 Clean Architecture and [engineering standards](../conventions/engineering-standards.md):

1. **Registry / Factory Map:** Use explicit registries or factory maps (Open/Closed) instead of per-provider or per-runtime `if/elif` chains.
2. **Strategy + `Protocol` (DI):** Define narrow `Protocol` ports for swappable behaviors and inject concrete implementations from Composition.
3. **Adapter:** Isolate subprocess, Docker, Git, HTTP, and DB I/O behind dedicated adapters that validate inputs and map low-level failures into typed domain/application errors.
4. **Repository + Unit of Work:** Keep persistence behind Repositories/Readers and coordinate multi-step business writes through `IUnitOfWork` (no raw session sprawl in Use Cases).
5. **DRY / Shared Pipeline Helper:** Extract genuinely repeated validation, path-guard, or pipeline steps into focused helpers instead of copy-pasting branches.
6. **Immutable DTO / Value Object + Early Return guard clauses:** Prefer frozen dataclasses/value objects at boundaries and flat early-return guard clauses over deep nesting.
7. **Null Object (No-Op):** Represent optional disabled collaborators (e.g., no-op notifier/logger) with an explicit Null Object rather than scattering `if x is not None:` checks.
- **KISS / YAGNI:** Keep solutions as simple as the approved AC requires; do not introduce speculative abstractions, unused indirection, or premature generalization.

## Implementation and scope control

- Follow [AGENTS.md scope and safety](../../AGENTS.md#scope-envelope--protected-paths), approved AC and the common architecture/standards. Preserve public contracts, invariants, security and compatibility. No speculative abstraction or unrelated cleanup. Retire only verified dead code/exceptions within approved scope. Use role-specific technical references only as needed.
- Map affected callers, dependencies, tests and fixtures with bounded searches; reuse TL evidence if it matches current base/revision. Stop discovery once implementation and verification are sufficiently mapped; reopen only for material changes or stale/conflicting evidence. Read access does not widen write authority.
- Apply LOW/MEDIUM/HIGH and protected-scope rules to each actual path, including renames, generated files and tests. Escalate outside-envelope, uncertain or protected changes before the affected edit. Request the smallest task amendment; continue only independently authorized work. Coordinate overlapping branches with TL. No wildcard, file-count quota, comment, role label or green CI grants permission.
- Test direct Use Case validation, affected contracts and negative/regression cases proportionately. Respect typed boundaries and import policy; use actual merged APIs rather than old designs. Do not silently relax security or verification to save quota.

## Finish and hand off

Iterate with focused positive/negative/regression tests. Review full diff vs approved base: AC, per-path risk/approvals, architecture, contracts, validation, correctness, security/effects and verification. Fix within scope; escalate others.

Before publishing, run scoped verification via `verify_fast` (changed-Python Ruff check/format, architecture policy check, and task-scoped tests) on the final candidate under current policy/task. Full `pytest` and PG16 suites run in hosted `pull_request` CI; do not claim skipped/unavailable checks passed. Reuse unchanged evidence only while valid; rerun affected checks after changes. Docs-only local Python checks may be N/A where no Python changed.

Use [one Draft PR handoff](../templates/handoff.md): checked self-review, PASS/FAIL/N/A/NOT VERIFIED, actual commands/exits/counts/skips, environment, tested/pushed SHA, CI links/scope and blockers. No default evidence Markdown. A green badge/self-report is insufficient.

If authorized, publish one Draft PR with the handoff evidence and actual current status. Verify current PR HEAD with the GitHub Coder skill and required single-run `pull_request` CI for that SHA; distinguish PR HEAD and `pull_request` synthetic merge ref and verify actual event/scope/jobs through authorized evidence. The installed ci command returns check/run summaries; if required job, checkout or merge-ref proof is unavailable, ask TL to supply verified evidence or report NOT VERIFIED. Do not invent a supported command, obtain broader credentials or claim READY from summary status alone. Update the same PR description with final observed CI links, tested SHA and results (not a second PR); if CI fails or is incomplete, do not claim ready. Pending status is `PR_OPENED / CI_PENDING` (short plain authorized coordination, not an unsupported structured skill event). Do not poll indefinitely or claim background monitoring.

**Handoff and blockers:** when required evidence is verified or a concrete blocker must be reported, post the GitHub PR Conversation notice using `github-coder` with actual task ID, PR and exact HEAD (or reply directly in the task handoff when operating under direct dispatch). Use the installed supported events `READY_FOR_TL_REVIEW`, `BLOCKED` or `CHANGES_ADDRESSED` as applicable; CHANGES_ADDRESSED alone is not review readiness. Use BLOCKED for an observed blocker even when verification is incomplete; report READY only after required CI/evidence. On ambiguous writes use the skill reconciliation procedure and preserve the same identity/body; no blind repeat. GitHub owns implementation/CI/review evidence; PostgreSQL Task DB + Auth0 CIMD MCP owns task state. New HEAD invalidates old SHA-bound evidence/review; TL reviews independently, Owner alone merges.

## Resume and review findings

Resume the same authorized task/session/branch/worktree; reconcile current complete contract, HEAD, approval and approved follow-up. Review links are technical evidence, not extra permission. For a review correction, use the numeric ID from the linked native `#pullrequestreview-ID` permalink and the exact reviewed SHA from the verified routing context. Read the installed `github-coder` skill, select the review with `pr-reviews --number PR --review-id ID --expected-head SHA`, then retrieve its inline comments with `pr-review-comments --number PR --review-id ID --expected-head SHA`, following `next_page` until null. Verify the review author (`wf-teamlead[bot]`), PR, ID, submitted/non-dismissed state, reviewed commit, task/round and actionable findings against the approved follow-up. An empty inline list is valid; the review body can contain all findings. A reviewed HEAD may be the approved pre-fix HEAD on resume; verify current PR HEAD separately and reconcile any unexpected advance rather than applying stale findings. If review/inline retrieval is unavailable, incomplete, stale or inconsistent, report the read/delivery blocker; no anonymous API, credential substitution or fallback to duplicate issue comments. Resume prompts only route the review URL and reviewed SHA; no duplicate findings or scope grant. Fix only approved scope, add regression evidence, publish new HEAD on the same Draft PR, rerun required `verify_fast` checks. Do not self-approve, merge, create duplicate PRs, or replay ambiguous effects. Follow the [manual review policy](../tech-lead-review-policy.md) for two-round escalation and stop on unresolved authorization or actual blockers. Report exact operation, error, scope/effect and smallest needed decision; do not repeat denied operations.
