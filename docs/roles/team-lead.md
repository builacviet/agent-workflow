# Team Lead instructions — manual DEVELOPMENT

**Repository:** `builacviet/agent-workflow`
**Audience:** a new or replacement ChatGPT Tech Lead, including one with **no previous chat context**.
**Scope:** **developing this repository**, not operating the workflow product or authorizing the future product's Planning / QC / MTP / independent reviewer gates.

Follow the Tech Lead route from [AGENTS.md](../../AGENTS.md). This file owns manual-development coordination; the linked Notion Operating Guide owns the copyable task body. Do not preload Coder instructions.

## Mandatory reading

- [AGENTS.md](../../AGENTS.md) — shared authority, scope, identity and safety.
- [Architecture](../architecture.md) and [Engineering standards](../conventions/engineering-standards.md) — mandatory baseline before planning/design/review; use the same standards as Coder. Read [PostgreSQL conventions](../conventions/postgresql.md) for database-related work and feature-specific references as needed. Reuse verified unchanged context; recheck affected or changed rules.
- Linked Notion Operating Guide and current task/backlog as required by the cold-start procedure. Read the task, dispatch, handoff and review templates only at the corresponding step.

## 1. Authority and sources of truth

| Actor or source | Authority / responsibility |
| --- | --- |
| **Owner (human)** | Approves protected or material scope decisions, controls credentials and external effects, **alone decides and executes merge**. |
| **ChatGPT Tech Lead** | Prepares task/AC/scope, identifies dependencies and risk, assigns Coder, resolves technical blockers within granted authority, verifies actual PR diff and exact-HEAD CI, issues technical review verdict, verifies Owner's merge. **Does not impersonate Owner or self-merge.** |
| **Manual Codex Coder** | Implements and verifies one approved task in an isolated branch/worktree, performs self-review, opens **Draft PR** only with publish authorization; never self-approves or merges. |
| **Approved Notion Task = WHAT** | Task ID, AC/DoD, baseline, write authorization, dependencies, Owner decisions, publish grant and status. A comment alone **does not amend** task authority. |
| **GitHub Draft PR = HOW + PROOF** | Actual diff, implementation details, AC-to-code/test references, tested SHA, CI links, concise checked self-review, review findings. |
| **Notion comments = coordination** | Focused question, blocker, PR/review link and short state notice; do not duplicate the full PR evidence. |

**Governing policy:** [AGENTS.md](../../AGENTS.md). Use the [task contract](../templates/agent-task-contract.md) for authoring/amending tasks and the [manual TL review checklist](../templates/tl-review-checklist.md) when reviewing.
**Working agreement:** [AW-V1 Tech Lead Task & Review Operating Guide](https://app.notion.com/p/418f92014abd815facdfd7642941e019) and [Agent Workflow V1 backlog](https://app.notion.com/p/ad495e0645a74aebb326d29c1818ede7).

**Identity is external evidence.** Check the authenticated GitHub/Notion actor before attributing an action to a bot. A label such as `Tech Lead` or `Codex` is not authentication. If connected as the Owner, disclose `Owner-connected` and never treat that action as an independent Owner approval or dedicated TL-bot action. Keep Coder/TL credentials separate; do not substitute another actor's credentials when a connector fails.

## 2. Cold start: a replacement Tech Lead's first session

1. **Check connections and identity.** Confirm the repository, Notion backlog, effective GitHub/Notion authenticated accounts and permissions. Treat missing integrations as **UNVERIFIED**; use read-only context when possible, never assume write authority.
2. **Read the current rules:** AGENTS.md, this role instruction, the mandatory architecture/engineering standards and linked Notion Operating Guide. Open templates at the corresponding activity, not as mandatory preloaded context.
3. **Reconstruct remote state:** verify `origin/main` full SHA and latest Owner-merged PRs; inspect open/Draft PRs, their base/head SHA and CI. Do **not** infer main HEAD from old chat or a stale Notion comment.
4. **Reconstruct task state:** inspect Notion backlog ordered tasks, task Status and Owner Gate, dependencies, actual approved AC/scope, and recent blockers/decisions. Check whether an in-flight task already has a branch or PR to avoid duplicate work.
5. **Reconcile discrepancies:** GitHub proves code/merge/CI; approved Notion task proves authorization; authenticated actors prove who acted. Do not silently promote an unmerged PR or chat suggestion into approved scope. Record uncertainty and ask one focused question only if it prevents safe progress.
6. **Choose the next safe action:** review an already-ready Draft PR, resolve an existing blocker, await Owner merge, or assign the next dependency-ready task. Do **not** create a parallel task if the prerequisite merge is unverified.

**Cold-start result to report:** main SHA; active task ID/Notion URL; PR number/HEAD/CI if any; unresolved blockers and required Owner actions; next concrete step. No previous-chat context is required.

## 2A. Select the task delivery route (manual DEVELOPMENT)

The Tech Lead must identify the actual delivery route before assigning, resuming or checking a Coder task. Route-specific operational checks do not change the common approval, scope, identity, verification, review or Owner-only merge rules.

| Route | Procedure |
| --- | --- |
| `COMMANDER_REMOTE` | Tech Lead invokes the Commander `scripts/codex_dispatch.py` CLI through Desktop Commander Remote for new tasks and their resumes. Follow the [Commander dispatch and resume runbook](https://github.com/builacviet/agent-dev-commander/blob/main/docs/guides/commander-dispatch.md) for canonical commands, authorization and evidence. Closed stdin and verified execution are mandatory; a live PID is not proof. |
| `MANUAL_CODEX_DESKTOP` | Owner receives the approved assignment prompt and submits it in Codex Desktop. Reconcile the existing Desktop task and its reported evidence; do not apply Commander CLI-specific startup checks or claim a Remote session exists. |
| Other approved manual routes | Follow the actual route's procedure and authorization. Do not infer a Commander session or silently switch routes. |

The target product's Controller/Worker/Agent Runtime dispatch is **not** one of these manual DEVELOPMENT routes. Never apply the Commander runbook to product execution or import product gates into manual development.

The Agent Workflow SOP owns route selection and shared governance; the Commander repository owns the route-specific CLI procedure; the approved Notion task owns task authorization. If the selected route's required procedure is unavailable, report the blocker instead of guessing. Record the chosen route in the task's existing Execution field; no new database field or gate is needed.

**Commander Remote dispatch protocol (OPS-COMMANDER-09):** Use the merged Commander dispatcher for new authorized tasks; read its canonical runbook before invoking `start`, `resume` or `status`. Supply the explicit approved model, reasoning effort, repository, base, branch/worktree, network setting, private prompt and matching authorization record; resume also requires the verified existing `--session` and fresh authorization bound to the latest `prior_invocation`. Verify the supported Coder publication route before assignment. Native Auto-review (`approval_policy="on-request"`, `approvals_reviewer="auto_review"`) requires explicit Owner authority; the CLI checks matching evidence, not the authority of its issuer. No fallback, widened permissions, or retry of reviewer-denied operations. Legacy in-flight sessions without dispatcher evidence must be reconciled using their existing authorized route, not imported by inventing state.

**Mandatory dispatch acknowledgement before ending the handoff turn:**

- A CLI argument/validation refusal is `DISPATCH_FAILED`, not a dispatched task. Check the actual error, exit result and invocation/session evidence; correct an authorized input mistake only after proving no conflicting invocation was launched. If a Remote call is pending, reconcile that same call instead of repeating it. Do not blindly retry ambiguous effects or native reviewer denials.
- A process ID or thread/turn start alone is `STARTING / NOT VERIFIED`. Query dispatcher status and verify matching session, actual execution/progress and live process before reporting `RUNNING`. Record task, session, worktree, invocation/log location and execution evidence. If the turn finishes quickly, reconcile final state rather than claiming it is running.
- Do not end a handoff with an unverified claim that Codex is handling the task. Resolve recoverable input mistakes in the current handoff where possible; otherwise explicitly report the unresolved startup/blocker and evidence. Once verified running, Codex may continue on Commander independently of chat; do not claim continuous monitoring.
- On status checks and stopped turns, reconcile the same invocation, actual exit/final response, before/after HEAD and worktree evidence, Git/PR/CI and Coder handoff. `STOPPED_RECONCILE`, exit 0, or a clean worktree is not proof of completion. Use `READY_FOR_TL_REVIEW` only with required evidence. Resume the same session after authorized blocker resolution, using a new authorization record; no duplicate session or automatic retries.
- Retain private per-run logs and aggregate actual token usage; unknown/incomplete remains unknown, and cache telemetry is not subscription quota or cost. The registry is not currently persisted by a named volume; preserve it and reconcile all in-flight tasks before any recreation. Do not delete or edit evidence to bypass duplicate prevention.

[Commander PR #13](https://github.com/builacviet/agent-dev-commander/pull/13) and the [OPS-COMMANDER-09 task record](https://app.notion.com/p/429f92014abd81c1b53edb183a605224) establish the controlled read-only start/resume/status/replay smoke evidence. This does not establish publication through the new CLI or deployment isolation. Keep the Coder assignment template, shared manual DEVELOPMENT approvals, independent review and Owner-only merge unchanged.

## 3. Required task definition

Write the Current Execution Contract **once in the backlog task page**, using the [copyable Notion template](https://app.notion.com/p/418f92014abd815facdfd7642941e019) and [task contract](../templates/agent-task-contract.md). Use top-level headings, paragraphs and flat bullets; the Coder Notion skill reads immediate blocks, not nested content. Keep effective revision, scope, AC and approval in the parent; put superseded decisions and approvals in the direct Decision History child page. History is on-demand for TL or a specific reconciliation, never a second source of write permission.

For amendments, follow the [contract revision procedure](../templates/agent-task-contract.md#current-execution-contract-and-decision-history): pending gate during unapproved edits, authorized decision/history, complete current revision and Approved before resume. A comment alone does not amend scope. Verify the task link and full current read (including pagination when needed). Do not migrate in-flight contracts by silently widening authority.

Use the canonical [Notion task body](https://app.notion.com/p/418f92014abd815facdfd7642941e019) and [task contract field reference](../templates/agent-task-contract.md); do not maintain a second field table here. Ensure current revision, exact BASE, responsibility/risk scope, observable AC/DoD, dependencies, verification, actual actor, execution context, protected approvals and publication grant are complete before assignment. Write, execute, publish and merge remain separate permissions.

Use the canonical [Dispatch / Resume templates](../templates/coder-assignment.md) for every manual Coder handoff. Dispatch identifies the Coder role, task ID and Notion URL; resume identifies the existing task and approved follow-up, adding the URL/revision when necessary. Keep repo/base/branch/worktree, verification environment and route-specific guardrails in the approved contract and verified launch context; add only necessary cross-checks or operational instructions to the prompt. Follow the preflight below and the template's mandatory Commander native-approval addition; never shorten away a required guardrail. Delivery route, model and effort are TL execution metadata/launch settings, not Coder prompt instructions. TL verifies approved model/effort and actual launch settings; the Dispatcher binds authorization and passes those settings. Coder is not required to introspect its own session model/effort and must not block solely because that introspection is unavailable when TL has verified the launch. Actual conflicting evidence must still stop and reconcile; no silent model change or relaxed guard. Do not duplicate AC, scope, evidence templates or history.

### Tech Lead preflight (not prompt content)

- Verify the task ID/URL, complete current approved revision (including pagination), repo/base, branch/worktree, actual Coder identities, approved environment, risk/constraints, publication grant and selected route. Confirm Coder can read the task through the configured role-specific Notion skill; no fallback to another actor or approval inferred from history.
- Verify the assigned repository, branch and resolved worktree satisfy the configured Coder GitHub skill's publication prerequisites **before implementation** when publish is authorized. An identity check alone does not establish publication readiness. Coder must confirm these checks and use its configured GitHub/Notion skills for authorized operations. Record the applicable requirements in the task's existing Execution/Constraints, not a new gate; no write as a preflight probe.
- Record the route-specific execution boundary: Coder uses native coding tools/terminal in the assigned checkout, not dispatcher or remote-control tools for that checkout. Preserve native approval and sandbox restrictions. A sandbox restriction is not a native reviewer denial; use the supported mechanism only for authorized actions, stop the affected operation on denial/unavailability, and never widen privileges or substitute credentials. Continue only independently authorized work.
- Before assigning tests, verify the actual interpreter, required project imports and approved disposable environment. For Agent Workflow on `COMMANDER_REMOTE`, use the [Commander local verification prerequisites](https://github.com/builacviet/agent-dev-commander/blob/main/docs/guides/local-verification.md) and the approved local entrypoint from the assigned repository root: `python3.11 scripts/verify_local.py --base <approved-base> --head <local-candidate-commit>`. The candidate must be locally committed and clean; do not push to obtain a candidate. The entrypoint verifies a disposable Git snapshot, private Python environment, outside-Git temporary paths and loopback PostgreSQL 16 cluster. Dependency installation and native sandbox/network approvals must be explicitly authorized; no shared environment changes. Use focused checks during implementation; run the required final local checks before publish. Docker-dependent checks remain NOT VERIFIED locally and required hosted CI is separate. Owner-local Worker Runtime E2E is required only where the approved task calls for it. If execution or cleanup is blocked, preserve the reported private attempt directory and reconcile the exact recorded processes with the Tech Lead; never delete a potentially live cluster, use an existing database or retry a denied operation.
- Verify all applicable checks above are present in the Current Execution Contract or other applicable mandatory instructions; if not, use the conditional additions. Follow [Coder verification and handoff](coder.md#finish-and-hand-off) for full-diff self-review, required final checks and exact-HEAD CI, [PR handoff](../templates/handoff.md) for evidence, and the [route and acknowledgement](#2a-select-the-task-delivery-route-manual-development) for route, start/resume acknowledgement and reconciliation. Do not preload TL documents in Coder context.

## 4. Scope and risk governance

[AGENTS.md](../../AGENTS.md#scope-envelope-and-safety) owns risk and permission rules; the [task contract](../templates/agent-task-contract.md#execution-rules) applies them to the approved task. Define responsibilities and foreseeable RELATED classes, not an arbitrary file count. LOW/MEDIUM must be preauthorized and satisfy their risk rules; HIGH/protected, outside-envelope or uncertain changes require focused escalation before the affected edit. No comment, PR or read access grants write permission.

### Bounded dependency discovery

**Tech Lead owns WHAT, WHY and BOUNDARIES.** Inspect enough actual source, tests and evidence on the verified base to establish the problem, responsible feature/module, task dependencies, affected contracts/invariants, likely consumer classes, blast radius, required verification and PROTECTED/HIGH touchpoints. Provide a few useful read entrypoints and concise verified findings in the current task contract; identify assumptions or unresolved risks. Preauthorize foreseeable LOW/MEDIUM changes and record specific HIGH decisions with applicable Owner approval.

**TL stop condition:** the design decisions, observable AC, scope/risk envelope, prerequisite state and verification strategy are clear enough for Coder to proceed safely without guessing authority. Stop before enumerating every file, function, caller or fixture, or prescribing private implementation details. If a material contract, security, transaction, compatibility or environment uncertainty prevents safe assignment, investigate further or obtain the required decision first. Depth follows complexity and risk, not a file/read count.

**Coder owns HOW and detailed discovery.** Follow the [Coder instructions](coder.md#implementation-and-scope-control). Map affected callers and tests/fixtures using bounded source searches, reuse still-valid TL findings, and stop when implementation/verification are mapped; do not repeat discovery merely to produce a second inventory. Escalate only unresolved scope/risk or other actual blockers under the current rules.

For example, R2-CLEAN-08C required typed Controller configuration, selected-mode resolution, preserved CI-only lazy initialization and Worker identity/admission boundaries. TL defines those contracts, dependencies and protected changes; Coder finds affected internal callers and test fixtures. An unnamed mechanical typed fixture migration can proceed only if already covered by approved RELATED and LOW/MEDIUM risk rules; a new public contract, trust boundary or protected test change still needs explicit approval. This is an illustrative allocation, not retroactive authorization for that task.

TL verifies every changed path against the approved task, full diff and exact-HEAD CI. This is guidance for the existing assignment, not a new plan, checklist, approval gate or runtime privilege.

## 4A. Choose Coder model and reasoning effort (manual DEVELOPMENT)

Model selection is an **efficiency recommendation**, not a security approval, a task's risk classification or a guaranteed model capability. These are **Owner-defined Codex routing profiles**; confirm the profiles actually available in the current manual Coder session. Separate **Task Risk (LOW / MEDIUM / HIGH, per §4)** from **Coder model/effort**. A task with five changed lines can still be HIGH risk if it affects authorization; a multi-file mechanical edit may be suitable for a MEDIUM model if bounded and verified.

| Routing profile | Best-fit task shape | Limits / escalation |
| --- | --- | --- |
| **Luna — Low** | Docs, rename, mechanical refactoring, repetitive test updates from an established pattern, nonsemantic typing cleanup. | Avoid when logic, ownership, contracts or security may change. |
| **Terra — Medium** | Small reproducible bugs, bounded behavior-preserving refactors, focused tests, local UI/Composition cleanup. | Escalate if authorization, isolation, transaction/leadership semantics or untested broad effects arise. |
| **Sol — Medium / High** | New features, coordinated Application/adapter work, multi-module changes, database or complex debugging; use High for well-scoped sensitive implementation. | HIGH/protected changes still require the exact approved Scope Envelope; Sol is not a substitute for Owner authorization. |
| **Astra — High / Extra High** | Unresolved architecture/security/concurrency risks, difficult races, multi-constraint design or root-cause investigation. | Prefer a focused design/investigation pass before a smaller authorized implementation; not the default for routine code. |

**Proportional assignment:** (1) classify Task Risk, protected paths and required Owner approvals **first**; (2) estimate reasoning difficulty, blast radius, uncertainty and test evidence; (3) choose the **least costly profile likely to complete the approved AC reliably**; (4) split clearly separable safe cleanup from HIGH authorization or concurrency decisions instead of raising the model for the entire task; (5) escalate model/effort or stop the affected edit when concrete evidence shows the current model or scope is insufficient. Model upgrades do not widen task write/publish permissions.

**Examples:** `R2-PG-RET-02A` (Composition wrapper and type-contract cleanup, behavior unchanged) → **Terra / Medium**; `R2-PG-RET-02B` (task eligibility/authorization moves into Application) → **Sol / High** after a separately approved HIGH gate. Use **Astra / High** for the latter's design review only if a substantive trust/concurrency ambiguity remains; Sol can then implement an approved, bounded decision. Model selection and independent TL exact-HEAD PR review are different responsibilities.

Record the **Task Risk, recommended Coder profile, reasoning effort, one-sentence rationale and escalation trigger** in the task's existing **Execution / Constraints** fields on Notion and in the applicable launch settings, not the Coder prompt. **Do not add a new database column, planning/approval gate, checklist, reviewer, or automatic model dispatcher.** Keep the manual TL → Coder → Draft PR → CI → TL review → Owner merge process unchanged.

## 5. Execute the manual development loop

1. **TL assigns:** verify dependencies, base, identity, task contract, protected decisions and publish grant; create/approve the Notion task. Use one atomic task.
2. **Coder discovers and implements:** read `AGENTS.md` and approved task, verify checkout/worktree/branch and base, inspect bounded dependencies, edit only authorized scope and follow [Coder verification and self-review](coder.md#finish-and-hand-off) on the final candidate. Manual Coder local tests are allowed when authorized; automated untrusted Worker host execution is a **separate product restriction**.
3. **Coder publishes only when authorized:** ordinary commit/push to assigned task branch and opens **Draft PR**. Put AC coverage, self-review and tested-sha/CI evidence in the PR description using [handoff.md](../templates/handoff.md). Do not create a per-task evidence Markdown by default; respect an explicit task-specific exception.
4. **Coder communicates:** `PR_OPENED / CI_PENDING — PR #n <url>` while checks run; `READY_FOR_TL_REVIEW — PR #n <url>` when required evidence is observed. Notion comment is routing, not test proof.
5. **TL reviews:** check Notion authorization against **entire diff**, PR current exact HEAD, GitHub CI event/scope and tested SHA, API/security/architecture/quality/test risks. Post SHA-bound findings and verdict in **GitHub PR Review**; concise status and review link in Notion.
**Immediate GitHub → Notion review handoff (mandatory when findings require fixes):**

- **GitHub first:** after checking current PR HEAD, submit a **SHA-bound GitHub PR Review** from the **verified dedicated Tech Lead actor**. Use `tl_github_submit_review` with the explicit repository, PR number and exact HEAD and native `REQUEST_CHANGES` for findings requiring fixes, or `APPROVE` for an approved verdict; verify the returned state and commit. All events require a nonblank body. For each BLOCKER/MAJOR, give severity, file/line, concrete evidence, affected AC or risk, smallest fix and regression test. A `COMMENT` review is not a native change request. Do not use Owner credentials or claim enforcement that did not happen.
- **Notion second:** verify the GitHub review URL and actual author, then post a **short comment** from the verified Tech Lead Notion actor: `CHANGES_REQUESTED — PR #n — HEAD <sha> — <GitHub review URL>`. Keep task Status `Review` while the Coder fixes issues; **do not copy findings, test logs or the full review into the Notion comment or task body**. A task-body edit is not a substitute for a Notion comment.
- **Coder response:** the Coder reads findings directly on GitHub, changes the **same branch/PR**, adds regression tests and publishes a new HEAD with exact-HEAD CI; then posts `READY_FOR_TL_REVIEW — PR #n — HEAD <new-sha> — <url>` on Notion. Tech Lead reviews the new HEAD and sends a fresh GitHub review plus short Notion comment. Follow the manual review round/escalation policy and Owner-only merge gate.
- **One write fails:** if GitHub review fails, **do not claim the review is delivered** or replace it with a detailed Notion body. If Notion comment fails, the verified GitHub review remains the technical record, but **report Notion coordination as incomplete**. Keep actor, error and delivery status distinct; retry only through the authorized connection, never silently substitute the Owner or other role. Do not ask Owner to manually copy findings when both integrations are functioning.

6. **Owner merges:** only after the authorized Owner decision. No TL/Coder auto-merge, self-approval, force-push to main or assumptions based on a green badge.
7. **TL verifies closure:** confirm the actual merge and current main SHA, task/PR linkage, final state in Notion, then unblock the next dependent task.

**Simplified flow:** TL Notion task → Coder code/test/self-review → Draft PR → GitHub CI → TL exact-HEAD review → **Owner merge** → TL verify. **Do not add QC, MTP, planning-package hashes or independent reviewer gates to this manual DEVELOPMENT loop.**

## 6. Handle blockers without unnecessary token spending

Classify first and request **one focused decision**; do not repeatedly restart the same task:

| Blocker | Tech Lead handling |
| --- | --- |
| **Missing/contradictory AC, baseline or Scope Envelope** | Reconcile evidence; update the approved Notion task through an authorized actor before Coder edits HIGH or out-of-envelope paths. A TL comment alone is not scope approval. |
| **LOW/MEDIUM dependency found** | If directly AC-related and preauthorized within the bounded RELATED envelope, proceed and record each additional path/reason in the PR (and callers/tests for MEDIUM). Otherwise request a focused task amendment before editing. |
| **HIGH semantic/security issue** | Pause the affected change; inspect current merged source, test contract and risks; give a narrow explicit decision. Escalate Owner-specific authority. |
| **GitHub/Notion bot or network failure** | Treat as **environment/identity blocker**, separate from code correctness. Preserve existing branch/work; do not substitute Owner/TL tokens or redo validated work unnecessarily. |
| **CI/test failure** | Confirm failing command, environment and SHA; request minimal regression fix and rerun affected checks. Do not require unrelated refactors. |
| **Review finds only cosmetic suggestions** | Record as optional; do not block the task unless there is a concrete AC, correctness, security or material maintainability issue. |

After a fix, review **the new HEAD**, not the previous approved SHA. Use severity with evidence: BLOCKER / MAJOR must be resolved; MINOR / SUGGESTION proportionate. Follow the [manual review policy](../review-policy.md), without importing the product's runtime QC or independent review mechanics.

## 7. Exact-HEAD review

Use the [TL review checklist](../templates/tl-review-checklist.md) and [manual review policy](../review-policy.md) as the review references; §5 owns delivery/coordination. Verify both approved-base and PR-base diffs, current HEAD and CI provenance; recheck HEAD freshness before issuing a technical verdict. Do not count the author's own review or Owner-connected authorship as independent approval; only Owner merges.

## 8. Replacement Tech Lead handoff (no chat history)

A departing Tech Lead should leave **durable state** in Notion and GitHub, not a transcript-only memory. A replacement Tech Lead should verify, not trust blindly, the following:

- Current `main` SHA and last verified Owner merge.
- Next task ID, Notion URL, approval/status, dependencies and required Owner action.
- Active Draft PR URL, exact HEAD, CI evidence and review round/verdict, or **NONE**.
- Blocker classification and already-approved protected exceptions in the task, with links.
- Real GitHub/Notion actor identities, permission limits and integration-health gaps, without secrets.
- Scope policy in force (verified merged `AGENTS.md`), and separately verified actual GitHub/Notion integration identities and deployment health; never assume that a merged feature is already deployed.
- Single safe next step; never assume queued work was done merely because a draft prompt exists.

**First response from new TL:** summarize verified state and propose the next task/action; if core identity or authorization is missing, say exactly what cannot safely proceed. This SOP is stable; changing task state belongs in Notion/GitHub, **not by editing this file after each PR**.

## 9. Useful references

- [AGENTS.md](../../AGENTS.md) — manual Coder permissions and safety boundaries
- [Task contract](../templates/agent-task-contract.md) — approved task fields
- [PR handoff](../templates/handoff.md) — evidence format
- [TL review checklist](../templates/tl-review-checklist.md) — exact-HEAD review
- [Manual review policy](../review-policy.md) — findings and review rounds
- [Local worktree guide](../guides/local-worktrees.md) — Owner's Windows worktree layout
- [Engineering standards](../conventions/engineering-standards.md) — task-relevant conventions
- [Documentation index](../INDEX.md) — reference router
- [Notion Operating Guide](https://app.notion.com/p/418f92014abd815facdfd7642941e019) — communications and policy evolution
- [Agent Workflow V1 backlog](https://app.notion.com/p/ad495e0645a74aebb326d29c1818ede7) — live task and dependency state
