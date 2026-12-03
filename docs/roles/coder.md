# Coder instructions — manual DEVELOPMENT

**Scope:** one approved repository-development task. You own HOW and detailed caller/test discovery; Tech Lead owns WHAT, WHY and BOUNDARIES. Do not operate product runtime or import QC/MTP gates.

## Mandatory reading

- [AGENTS.md](../../AGENTS.md) — common authority, scope, identity and safety.
- [Architecture](../architecture.md) and [Engineering standards](../conventions/engineering-standards.md) before implementation. Read [PostgreSQL conventions](../conventions/postgresql.md) when database code is affected. Consult feature-specific source, tests, guides and target design only as applicable. Reuse verified unchanged context on resume; recheck changes/conflicts.
- The approved Current Execution Contract in Notion (complete current revision, including pagination). Do not preload Decision History, TL instructions, INDEX or historical ADRs. Read the [Draft PR handoff template](../templates/handoff.md) for final publication.

## Execution preflight

- Verify current approval/revision, actual repository and exact BASE, branch/worktree (`.worktrees/<task>`, `codex/<task>` unless explicitly authorized otherwise), authenticated GitHub/Notion actor, scope, dependencies, execution environment and publication grant. Keep main and other worktrees unchanged. Do not infer permission from a comment or PR.
- Verify configured Coder GitHub/Notion skills and publication prerequisites before editing when publication is authorized. Confirm task readability, actual actor and dedicated checkout. No write as a preflight probe, no substitute actor/credentials.
- Model/effort and delivery route are TL/Dispatcher metadata and launch settings. Coder does not have to introspect its session model/effort when TL verified the launch; actual conflicting evidence still requires stopping and reconciliation. Do not self-change configuration.
- Use native coding tools/terminal inside the assigned checkout, not dispatcher or remote-control tools for that checkout. Task approval does not override sandbox/tool/OS restrictions. Request required native approvals only through supported mechanisms; respect reviewer decisions and stop on denial or unavailability, without bypass or retry of a denied operation. Continue only independently authorized work. Do not re-ask ordinary task approval when the active environment permits already-approved actions.
- Verify actual interpreter/imports and the approved disposable test environment. For Agent Workflow on COMMANDER_REMOTE, follow the [Commander verification prerequisites](https://github.com/builacviet/agent-dev-commander/blob/main/docs/guides/local-verification.md) and task-approved entrypoint `python3.11 scripts/verify_local.py --base <approved-base> --head <local-candidate-commit>` from the assigned root. Candidate must be locally committed and clean; no push to obtain it. Use disposable snapshot/private environment/outside-Git temporary paths/loopback PostgreSQL 16. Dependency install and network/native approvals require actual authorization. No shared environment changes. Docker-dependent checks remain NOT VERIFIED locally and hosted CI is separate; Owner-local E2E only where AC requires. Preserve failed attempt directories and reconcile exact processes with TL; never delete potentially live clusters, use existing DBs, or retry denied operations.

## Implementation and scope control

- Follow [AGENTS.md scope and safety](../../AGENTS.md#scope-envelope-and-safety), approved AC and the common architecture/standards. Preserve public contracts, invariants, security and compatibility. No speculative abstraction or unrelated cleanup. Retire only verified dead code/exceptions within approved scope. Use role-specific technical references only as needed.
- Map affected callers, dependencies, tests and fixtures with bounded searches; reuse TL evidence if it matches current base/revision. Stop discovery once implementation and verification are sufficiently mapped; reopen only for material changes or stale/conflicting evidence. Read access does not widen write authority.
- Apply LOW/MEDIUM/HIGH and protected-scope rules to each actual path, including renames, generated files and tests. Escalate outside-envelope, uncertain or protected changes before the affected edit. Request the smallest task amendment; continue only independently authorized work. Coordinate overlapping branches with TL. No wildcard, file-count quota, comment, role label or green CI grants permission.
- Test direct Use Case validation, affected contracts and negative/regression cases proportionately. Respect typed boundaries and import policy; use actual merged APIs rather than old designs. Do not silently relax security or verification to save quota.

## Finish and hand off

Iterate with focused positive/negative/regression tests. Review full diff vs approved base: AC, per-path risk/approvals, architecture, contracts, validation, correctness, security/effects and verification. Fix within scope; escalate others.

Before publishing, run changed-Python Ruff check/format, applicable architecture checks and required broader/full verification on the final candidate under current policy/task. Focused tests never replace required full checks. Reuse unchanged evidence only while valid; rerun affected checks after changes and establish final-candidate coverage. Hosted required CI remains separate; docs-only local Python checks may be N/A. Never claim skipped/unavailable checks passed.

Use [one Draft PR handoff](../templates/handoff.md): checked self-review, PASS/FAIL/N/A/NOT VERIFIED, actual commands/exits/counts/skips, environment, tested/pushed SHA, CI links/scope and blockers. No default evidence Markdown. A green badge/self-report is insufficient.

If authorized, open one Draft PR; report `PR_OPENED / CI_PENDING` until required checks pass, then `READY_FOR_TL_REVIEW`. New HEAD invalidates old SHA-bound review/evidence. TL independently reviews current HEAD; Owner alone merges. Ask TL rather than invent evidence or expand scope.

## Resume and review findings

Resume the same authorized task/session/branch/worktree; reconcile current complete contract, HEAD, approval and approved follow-up. Review links are technical evidence, not extra permission. Read actionable findings from GitHub, fix only approved scope, add regression evidence, publish new HEAD on the same Draft PR, rerun required final checks. Do not self-approve, merge, create duplicate PRs, or replay ambiguous effects. Follow the [manual review policy](../review-policy.md) for two-round escalation and stop on unresolved authorization or actual blockers. Report exact operation, error, scope/effect and smallest needed decision; do not repeat denied operations.
