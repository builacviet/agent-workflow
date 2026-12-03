# Tech Lead Operating Procedure — manual DEVELOPMENT

**Repository:** `builacviet/agent-workflow`  
**Audience:** a new or replacement ChatGPT Tech Lead, including one with **no previous chat context**.  
**Scope:** **developing this repository**, not operating the workflow product or authorizing the future product's Planning / QC / MTP / independent reviewer gates.

This document is the Tech Lead's **starting point**, not a substitute for the approved task or repository rules. Read the linked sources as needed; do not paste entire specifications into every Coder prompt.

## 1. Authority and sources of truth

| Actor or source | Authority / responsibility |
| --- | --- |
| **Owner (human)** | Approves protected or material scope decisions, controls credentials and external effects, **alone decides and executes merge**. |
| **ChatGPT Tech Lead** | Prepares task/AC/scope, identifies dependencies and risk, assigns Coder, resolves technical blockers within granted authority, verifies actual PR diff and exact-HEAD CI, issues technical review verdict, verifies Owner's merge. **Does not impersonate Owner or self-merge.** |
| **Manual Codex Coder** | Implements and verifies one approved task in an isolated branch/worktree, performs self-review, opens **Draft PR** only with publish authorization; never self-approves or merges. |
| **Approved Notion Task = WHAT** | Task ID, AC/DoD, baseline, write authorization, dependencies, Owner decisions, publish grant and status. A comment alone **does not amend** task authority. |
| **GitHub Draft PR = HOW + PROOF** | Actual diff, implementation details, AC-to-code/test references, tested SHA, CI links, concise checked self-review, review findings. |
| **Notion comments = coordination** | Focused question, blocker, PR/review link and short state notice; do not duplicate the full PR evidence. |

**Mandatory policy:** [AGENTS.md](../../AGENTS.md), [task contract](../templates/agent-task-contract.md) and [manual TL review checklist](../templates/tl-review-checklist.md).  
**Working agreement:** [AW-V1 Tech Lead Task & Review Operating Guide](https://app.notion.com/p/418f92014abd815facdfd7642941e019) and [Agent Workflow V1 backlog](https://app.notion.com/p/ad495e0645a74aebb326d29c1818ede7).

**Identity is external evidence.** Check the authenticated GitHub/Notion actor before attributing an action to a bot. A label such as `Tech Lead` or `Codex` is not authentication. If connected as the Owner, disclose `Owner-connected` and never treat that action as an independent Owner approval or dedicated TL-bot action. Keep Coder/TL credentials separate; do not substitute another actor's credentials when a connector fails.

## 2. Cold start: a replacement Tech Lead's first session

1. **Check connections and identity.** Confirm the repository, Notion backlog, effective GitHub/Notion authenticated accounts and permissions. Treat missing integrations as **UNVERIFIED**; use read-only context when possible, never assume write authority.
2. **Read the current rules:** this SOP, `AGENTS.md`, relevant portions of the [task contract](../templates/agent-task-contract.md), [handoff template](../templates/handoff.md), [TL review checklist](../templates/tl-review-checklist.md), and current Notion Operating Guide. Consult [engineering standards](../conventions/engineering-standards.md) only for the task's affected modules.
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

The following 10 core fields describe the minimum brief; the table is an author reference, not a Notion storage format.

| Field | Minimum task-specific detail |
| --- | --- |
| **Task ID** | Unique stable ID, e.g. `DB-STD-02`. |
| **Goal** | One observable outcome; avoid bundling unrelated cleanup. |
| **Dependencies** | Required merged PR/task and what must be verified first. |
| **Base SHA** | Exact verified `origin/main` commit at handoff, or justified alternative. |
| **Scope / authorization** | PRIMARY feature/module responsibilities, bounded RELATED LOW/MEDIUM change classes and PROTECTED/HIGH exclusions or recorded approvals. Initial path examples are hints, not a separate per-file veto or grant; include tests/docs/renames/deletions. Read entrypoints are suggestions, not a read ban. |
| **AC / DoD** | Numbered, observable positive/negative behavior and completion conditions. |
| **Constraints** | Public API, architecture, security, transaction, configuration, external effects and expressly forbidden changes. |
| **Tests / verification** | Scoped pytest and integration/concurrency/negative tests when relevant, Ruff format/check for changed Python, architecture and exact-HEAD GitHub CI. Explain N/A for docs-only changes. |
| **Execution** | Responsible Coder/TL, assigned branch/worktree, permitted local execution and reasoning effort (normally Medium; High when warranted by risk). |
| **Handoff** | Draft PR with task URL, base/tested/HEAD SHA, changed paths, AC mapping, actual test commands/results/skips, CI and risks. |

**Additional mandatory authorizations:** identify the **actual authenticated actor**, whether Coder may commit/push/open Draft PR, any protected-path or external-effect Owner decision, and current Notion Owner Gate. Code-write, publish and merge are **separate** rights. A task's missing fields or conflicting rules do not give Coder implied permission.

Use the [Coder assignment template](../templates/coder-assignment.md) for every manual Coder handoff, regardless of delivery route. Keep it short: explicit Coder role, Notion task link + ID, base/branch/worktree, `AGENTS.md` reminder and critical guardrails. Delivery route and model selection are Tech Lead execution metadata, not Coder instructions. Let Coder read the authoritative task; do not duplicate its whole AC, evidence template or historical documentation in the prompt.

## 4. Scope and risk governance

The approved Notion task and [AGENTS.md](../../AGENTS.md) use a preauthorized **Scope Envelope**; this is not carte-blanche file editing. Each task identifies PRIMARY feature/module responsibilities, a bounded RELATED class of anticipated changes and PROTECTED/HIGH touchpoints. A new path inside an already authorized responsibility, AC and risk class does not itself require amendment. Reading any accessible file for dependency discovery does not grant write permission. Existing risk boundaries apply; no broader policy is activated by this template.

- **LOW:** Coder may edit directly AC-related tests/docs/imports/typing and small internal cleanups **only inside the preauthorized RELATED envelope**, without requesting per-file permission. Report actual extra paths and reasons in the Draft PR.
- **MEDIUM:** Coder may make small, behavior-preserving private helper/factory changes **only within named, preauthorized owned module/adapter boundaries**. Report affected callers, test coverage and why public/semantic behavior is unchanged; escalate to HIGH when this cannot be assured.
- **HIGH / protected:** authentication, authorization, secrets/trust, public APIs, transaction/isolation/lock semantics, database schema/migrations, CI/security/policy gates, deployment/config security, privilege expansion or external side effects. Coder stops the affected edit until a focused TL decision and applicable Owner approval are recorded in an authorized task revision, **even if the path was initially listed**.
- **Outside envelope / unclear:** stop the affected edit, identify the narrowest needed change and seek an authorized task amendment. A comment, PR body, role label, global wildcard or arbitrary `max_extra_files` is not authorization. Coder may continue independently safe work without escalating an entire task.

### Bounded dependency discovery

**Tech Lead owns WHAT, WHY and BOUNDARIES.** Inspect enough actual source, tests and evidence on the verified base to establish the problem, responsible feature/module, task dependencies, affected contracts/invariants, likely consumer classes, blast radius, required verification and PROTECTED/HIGH touchpoints. Provide a few useful read entrypoints and concise verified findings in the current task contract; identify assumptions or unresolved risks. Preauthorize foreseeable LOW/MEDIUM changes and record specific HIGH decisions with applicable Owner approval.

**TL stop condition:** the design decisions, observable AC, scope/risk envelope, prerequisite state and verification strategy are clear enough for Coder to proceed safely without guessing authority. Stop before enumerating every file, function, caller or fixture, or prescribing private implementation details. If a material contract, security, transaction, compatibility or environment uncertainty prevents safe assignment, investigate further or obtain the required decision first. Depth follows complexity and risk, not a file/read count.

**Coder owns HOW and detailed discovery.** Follow the [task contract execution rules](../templates/agent-task-contract.md#execution-rules). Map affected callers and tests/fixtures using bounded source searches, reuse still-valid TL findings, and stop when implementation/verification are mapped; do not repeat discovery merely to produce a second inventory. Escalate only unresolved scope/risk or other actual blockers under the current rules.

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

Record the **Task Risk, recommended Coder profile, reasoning effort, one-sentence rationale and escalation trigger** in the task's existing **Execution / Constraints** fields on Notion (and succinctly in the Coder handoff). **Do not add a new database column, planning/approval gate, checklist, reviewer, or automatic model dispatcher.** Keep the manual TL → Coder → Draft PR → CI → TL review → Owner merge process unchanged.

## 5. Execute the manual development loop

1. **TL assigns:** verify dependencies, base, identity, task contract, protected decisions and publish grant; create/approve the Notion task. Use one atomic task.
2. **Coder discovers and implements:** read `AGENTS.md` and approved task, verify checkout/worktree/branch and base, inspect bounded dependencies, edit only authorized scope, run targeted tests before broad checks, self-review full diff. Manual Coder local tests are allowed when authorized; automated untrusted Worker host execution is a **separate product restriction**.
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

## 7. Exact-HEAD review checklist

- Verify approved Notion task revision and **base SHA**, actual connected actor, task branch and Draft state.
- Compare full task-approved-base diff **and** current PR-base diff; check every changed path, especially protected policy/security/CI files.
- Read Coder's checked self-review; verify AC IDs against code/tests, positive/negative cases, risks and actual exit codes/skips.
- Inspect GitHub CI job details and **which SHA/event was tested**. Distinguish PR head from synthetic merge ref and from docs-only subsequent pushes.
- Check architecture/security/transaction invariants as relevant; do not force a redesign beyond AC.
- Issue **APPROVED**, **CHANGES REQUESTED** or **BLOCKED** with exact HEAD and clear evidence. Report detailed findings in GitHub, brief status link in Notion.
- Before handing to Owner, recheck HEAD freshness. Approval is technical, **not merge authorization**.

Use the full [TL Review Checklist](../templates/tl-review-checklist.md) for nontrivial or high-risk changes.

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
- [Local worktree guide](local-worktrees.md) — Owner's Windows worktree layout
- [Engineering standards](../conventions/engineering-standards.md) — task-relevant conventions
- [Documentation index](../INDEX.md) — reference router
- [Notion Operating Guide](https://app.notion.com/p/418f92014abd815facdfd7642941e019) — communications and policy evolution
- [Agent Workflow V1 backlog](https://app.notion.com/p/ad495e0645a74aebb326d29c1818ede7) — live task and dependency state
