# Agent Workflow V1 — authorized implementation task contract

Use these fields in the **approved Notion task** or explicit Owner/TL assignment. This template does not grant permission by itself. The copyable task body below is the canonical template. [AGENTS.md](../../AGENTS.md) remains the governing repository policy.

## Current Execution Contract and Decision History

For new Notion tasks, keep the backlog task page itself as the single Current Execution Contract. Record its revision, current approval, and the task-specific fields below using top-level headings, paragraphs and flat bullets; do not hide mandatory authorization or AC in tables, toggles or nested blocks. The table below is a reference for authors, not the storage format. Put superseded proposals, approvals and amendments in a direct child page named Decision History, not in the parent contract. The child page records revision, decision, actor/date, rationale and previous/new authorization; it is historical evidence, not separate permission.

The existing role-scoped Notion skill reads the task page and its immediate blocks (paginate if required); it does not recursively retrieve child-page content. Coder reads the current task, not Decision History by default. Read history only for a specific authorized reconciliation need. If a read is incomplete, the revision is unclear, or approval conflicts with scope, stop the affected action and ask TL. Do not reconstruct authority from old decisions or comments.

For a proposed amendment, TL sets Owner Gate Pending before changing authorization, preserves the previous decision in history, and obtains the required approval. Publish the complete current revision with effective scope/AC/constraints/approval before restoring Approved and dispatching or resuming; do not send a resume against a partially updated contract. No approval is implied by a revision number or a history entry. Existing in-flight tasks retain their approved contract; migrate only through an authorized revision without expanding scope.

| Field | Required task-specific value |
| --- | --- |
| Task ID / goal / acceptance criteria (AC) | Observable behavior and done conditions |
| Responsible Coder and Tech Lead | Manual assignment; distinct **authenticated actor identity** on GitHub/Notion when configured; if not, mark identity UNVERIFIED and record actual connected actor |
| Approved repository + base branch / exact base SHA | Immutable reference for diff review |
| Worktree path / task branch | `.worktrees/<task>` / `codex/<task>` unless explicitly approved |
| Module ownership | Relevant modules; check `architecture/policy.toml` on boundary changes |
| **Suggested read entrypoints** | A few high-value source/test paths or symbols (typically 2–3), with concise verified findings or evidence references where useful; hints, **not a read allowlist**, exhaustive caller inventory or prescribed implementation |
| **PRIMARY write scope** | Owned feature/module and responsibility bounded by AC and explicit exclusions; likely paths are discovery hints, not an independent grant or an exclusive file list. Apply the existing risk rules to every edit. |
| **Bounded RELATED Scope Envelope** | Define allowed classes of directly affected callers/tests/fixtures/docs/imports/typing (LOW only when the change meets the existing LOW rule) and, only if expressly preauthorized, behavior-preserving private helpers/factories within named owned modules (MEDIUM); include boundaries/exclusions. A path not named initially needs no amendment when the edit is already authorized by responsibility, risk and AC; every changed path needs an AC-linked reason in PR. |
| **PROTECTED / HIGH exclusions and approvals** | List known trust/CI/policy/public API/transaction/isolation/schema/migration/deployment/external-effect touchpoints; record focused TL + applicable Owner approval **in the task before the edit**, even if named above |
| Public APIs and cross-module dependencies | Expected compatibility or authorized change |
| DB/schema/migration and external effects | Explicitly permitted changes or NONE |
| Trust/security boundary impacts | Explicit impacts or NONE |
| Required verification | Relevant unit/negative/regression tests, DB integration, Ruff/CI as applicable |
| Coder execution model / effort | TL-owned Coder launch model/reasoning effort; TL separately determines risk-based review coverage without an Owner thinking-setting gate. Follow [TL instructions](../roles/tech-lead.md#3-required-task-definition) and [review policy](../tech-lead-review-policy.md). |
| Dependencies and blockers | Verified prerequisite task/PR, affected shared contracts, known integration/risk boundaries and unresolved decisions that could prevent safe implementation; distinguish evidence from assumptions |
| **Manual publish authorization** | Record YES/NO and the exact approved repository, assigned branch and permitted ordinary commit/push + Draft PR scope. Reflect only the approved scope in the dispatch/resume prompt; it is not a new grant or native approval. No force-push or merge |
| **Execution environment / permission reuse** | Specify manual development context, task-authorized local commands, optional Docker/build effects, Coder App publication rights, and what to do if a sandbox/tool actually denies execution. Prior approval never overrides system restrictions |
| Review / rollback considerations | Important failure modes and recovery |
| GitHub PR / Notion communication | Task links to PR; Notion Comments carry short status and PR/review links only, never duplicate technical evidence |
| Handoff format | Checked evidence in [Draft PR template](handoff.md), not a new task evidence file |

## Copyable Notion task body

Copy this skeleton into an individual [backlog task](https://app.notion.com/p/ad495e0645a74aebb326d29c1818ede7). Fill task-specific values in Vietnamese, keeping technical identifiers in English. Use flat headings and bullets. See the contract fields above and the governing role/policy references; the skeleton is not a permission grant. Do not copy general procedures or historical evidence into each task.

```markdown
## Current Execution Contract — <revision>

- Owner approval: <Pending/Approved, actor, date, decision>

### Mục tiêu
<observable task outcome>

### Dependencies
- <verified prerequisite, evidence, blocker or assumption>

### Scope
- PRIMARY: <owned responsibility and boundary>
- RELATED: <bounded preauthorized related classes>
- PROTECTED/HIGH: <exclusions and focused pre-edit approvals>

### AC
- AC-01: <observable positive/negative behavior>

### DoD
- <required verification, independent review, Owner merge and reconciliation>

### Constraints
- <compatibility, invariants, security, approved external effects and exclusions>

### Verification
- <applicable focused/final checks and hosted CI; evidence requirements>

### Execution
- <repository, exact BASE, branch/worktree, Coder/TL and actual actors>
- <approved route, environment, risk, Coder model/effort and rationale>
- <publication YES/NO, actual permitted actions and destination>
- <task-specific approval, escalation and recovery constraints>

### Read Entry Points
- <few relevant paths/symbols and evidence links>

### Handoff
- <PR/evidence link and short status routing>
```

Record task-specific Owner decisions and amendments in the task and its Decision History according to the revision procedure above. See [TL development loop](../roles/tech-lead.md#5-execute-the-manual-development-loop) and [Coder handoff](../roles/coder.md#finish-and-hand-off) for coordination; do not duplicate their procedures. The [integration guide](../guides/mcp-techlead-integrations.md) owns connector and expected identity references.

## Execution environment and sandbox authorization — manual DEVELOPMENT

Include an explicit **Execution environment** clause in each approved Notion task. The following text is a reusable default; the task must identify any narrower permissions, conditions or exclusions:

> **Execution environment (manual development):** Use the assigned isolated task worktree and the tools/permissions already available to this Codex session. When Owner Gate is Approved, proceed with task-scoped repository inspection, edits within the approved Scope Envelope, and local Ruff/pytest/build checks without asking the Owner to approve the same ordinary actions again. Use Docker/disposable service tests **only if** that specific external effect is approved in the task and supported by the environment. If the task grants publication, use the configured, verified Coder App for ordinary push to the assigned task branch and one Draft PR. **Do not pause solely to re-ask whether an already-authorized command may run outside a sandbox when the active tool/session permits it.** Do not force-push, merge, deploy or change unrelated resources.

- **Task approval vs. runtime enforcement:** An approved task records which actions are *authorized*; it does not grant host access, disable sandboxing, elevate privilege, authorize credential access, or override a tool, OS or platform confirmation. Use the supported execution/approval mechanism and the permissions it actually provides. Never bypass a refusal by changing tools, disabling protections or moving execution to a less restricted context.
- **Only re-escalate an actual blocker:** If a command is denied by the tool/sandbox, needs an additional permission not previously granted, or would cross a protected/HIGH boundary, stop *that action*. State the exact blocked operation, the observed error/restriction and the smallest approval or environment change needed. Continue other safe, independently permitted work. Do not repeatedly request the same Owner approval when the problem is a technical enforcement restriction.
- **Distinct execution boundaries:** This clause applies to a **manual repository-development Codex session**, not to the product's untrusted automated Coder Worker. It grants no automated Worker host execution, Docker socket, privileged container, GitHub credential mount, production/shared database access, public deployment or Owner-only merge right. Keep write-scope, execution, publication and merge permissions separate.

## Execution rules

Use [common scope, authority and risk rules](../../AGENTS.md#scope-envelope--protected-paths), [Coder implementation and scope control](../roles/coder.md#implementation-and-scope-control) and [TL bounded discovery](../roles/tech-lead.md#bounded-dependency-discovery). This template defines task-specific fields, revision and environment clause; it does not repeat or supersede common policy. Keep task scope/approval in the Current Execution Contract, not comments or PR evidence.
