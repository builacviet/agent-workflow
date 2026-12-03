# Coder instructions — manual DEVELOPMENT

**Scope:** one approved repository-development task. You own HOW and detailed caller/test discovery; Tech Lead owns WHAT, WHY and BOUNDARIES. Do not operate product runtime or import QC/MTP gates.

## Mandatory reading

- [AGENTS.md](../../AGENTS.md) — common authority, scope, identity and safety; [README](../../README.md) — project purpose on cold start.
- [Architecture](../architecture.md) and [Engineering standards](../conventions/engineering-standards.md) before implementation. Read [PostgreSQL conventions](../conventions/postgresql.md) when database code is affected. Consult feature-specific source, tests, guides and target design only as applicable. Reuse verified unchanged context on resume; recheck changes/conflicts.
- The approved Current Execution Contract in Notion (complete current revision, including pagination). Do not preload Decision History, TL instructions, INDEX or historical ADRs. Read the [Draft PR handoff template](../templates/handoff.md) for final publication.

## Tools and Skills

| Skill/tool | Responsibility |
| --- | --- |
| `github-coder` | Dedicated Coder GitHub App: verify identity and repo, assigned branch/worktree, explicit-path commit, push, Draft PR create/update, current PR/CI reads and PR Conversation notices. |
| `notion-agent` | Use `--role coder` only: verify actual bot, read complete task/discussions with pagination, short authorized coordination comments. No task property/approval edits. |
| Native Codex tools | Source/test discovery, scoped edits, terminal and approved verification inside assigned checkout. Do not use TL plugins, Commander dispatch/remote-control tools, or product orchestration tools for implementation. |

Read the installed `SKILL.md` before using each skill, usually `~/.codex/skills/github-coder/SKILL.md` and `~/.codex/skills/notion-agent/SKILL.md` on Commander. Use the actual installed location/commands and verify prerequisites; do not assume a path or identity on another route. Select the explicit task repository and Coder role; run identity checks before first operation in the session and pin verified expected identities when supported. Skill instructions are operational procedures, not task authorization. Do not print credentials, substitute actors or invent missing capability. If a skill/read is unavailable or incomplete, stop the affected action and report concrete evidence.

## Execution sequence

1. Read the applicable merged instructions at the approved baseline, role, technical baseline and complete approved task; reconcile conflicts/changes with TL.
2. Verify assignment, identity, environment and permissions (below).
3. Discover affected code/tests; implement only authorized scope and run focused checks.
4. Self-review full diff and verify the final local candidate.
5. If authorized, publish one Draft PR with evidence; reconcile CI for exact HEAD.
6. Deliver verified handoff, or report pending/blocker; never self-approve or merge.

## Execution preflight

- Verify current approval/revision, actual repository and exact BASE, branch/worktree (`.worktrees/<task>`, `codex/<task>` unless explicitly authorized otherwise), authenticated GitHub/Notion actor, scope, dependencies, execution environment and publication grant. Keep main and other worktrees unchanged. Do not infer permission from a comment or PR.
- Verify task readability and actual role-specific identity; when publication is authorized, confirm GitHub skill publication prerequisites before editing (repo, branch, resolved worktree, configured actor and supported commands). Identity alone is insufficient; no write probe.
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

If authorized, publish one Draft PR with the handoff evidence and actual current status. Verify current PR HEAD with the GitHub Coder skill and required CI for that SHA; distinguish push HEAD and pull_request synthetic merge ref and verify actual event/scope/jobs through authorized evidence. The installed ci command returns check/run summaries; if required job, checkout or merge-ref proof is unavailable, ask TL to supply verified evidence or report NOT VERIFIED. Do not invent a supported command, obtain broader credentials or claim READY from summary status alone. Update the same PR description with final observed CI links, tested SHA and results (not a second PR); if CI fails or is incomplete, do not claim ready. Pending status is `PR_OPENED / CI_PENDING` (short plain authorized coordination, not an unsupported structured skill event). Do not poll indefinitely or claim background monitoring.

**Handoff and blockers:** when required evidence is verified or a concrete blocker must be reported, post the GitHub PR Conversation notice using `github-coder` with actual task ID, PR and exact HEAD, then a short Notion routing comment linking its verified permalink using `notion-agent` with matching task/PR/HEAD. Use the installed supported events `READY_FOR_TL_REVIEW`, `BLOCKED` or `CHANGES_ADDRESSED` as applicable; CHANGES_ADDRESSED alone is not review readiness. Use BLOCKED for an observed blocker even when verification is incomplete; report READY only after required CI/evidence. If blocked before a PR exists, use a plain Notion task/blocker comment without inventing PR/SHA. On ambiguous writes use the skill reconciliation procedure and preserve the same identity/body; no blind repeat. If one write fails, report which part was delivered. GitHub owns evidence, Notion routes. New HEAD invalidates old SHA-bound evidence/review; TL reviews independently, Owner alone merges.

## Resume and review findings

Resume the same authorized task/session/branch/worktree; reconcile current complete contract, HEAD, approval and approved follow-up. Review links are technical evidence, not extra permission. Read complete actionable findings from the linked top-level GitHub PR Conversation issue comment using the installed `github-coder` skill's `pr-comments` command; paginate as needed. Verify task/PR/round, reviewed HEAD, actual authorized author and native review URL against the approved follow-up and current PR state. A reviewed HEAD may be the approved pre-fix HEAD on resume; reconcile any unexpected advance rather than applying stale findings. Native review supplies the independent verdict, not the Coder read channel. Do not require native review or inline comment retrieval to obtain findings. If the linked comment is missing, incomplete, stale or conflicts with the approved task, report the read/delivery blocker. Notion comments and resume prompts route by link only; no duplicate findings or scope grant. Fix only approved scope, add regression evidence, publish new HEAD on the same Draft PR, rerun required final checks. Do not self-approve, merge, create duplicate PRs, or replay ambiguous effects. Follow the [manual review policy](../review-policy.md) for two-round escalation and stop on unresolved authorization or actual blockers. Report exact operation, error, scope/effect and smallest needed decision; do not repeat denied operations.
