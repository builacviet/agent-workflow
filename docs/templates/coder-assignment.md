# Coder assignment — manual DEVELOPMENT

These English templates start or resume an authorized task; they do not grant authority. [AGENTS.md](../../AGENTS.md) and the approved [Current Execution Contract](agent-task-contract.md) govern execution. Replace all placeholders with verified values.

## Dispatch

```text
ROLE: CODER
Task: <task_id>
Notion: <task_url>

Follow the applicable Coder instructions in AGENTS.md.
Read and execute the approved Current Execution Contract in Notion.
```

## Resume

```text
ROLE: CODER
Task: <task_id>

Resume the existing task.
Read the current approved Current Execution Contract and address:
<approved follow-up or review link>
```

Use the existing session, repository and worktree; reconcile current revision, HEAD and the approved follow-up. Include the Notion URL or revision if needed to identify the current contract unambiguously. A review link is technical evidence, not new scope or approval. Resume never grants additional permissions.

## Conditional additions

- Include repository, exact BASE, branch/worktree, revision or verification environment only where needed to identify or cross-check the assignment, or when the launch context/current contract cannot otherwise convey them reliably. Do not dispatch if required authority or environment is missing or conflicting; additional text cannot create authority.
- For `COMMANDER_REMOTE`, append the native-approval instruction required by the [Commander runbook](https://github.com/builacviet/agent-dev-commander/blob/main/docs/guides/commander-dispatch.md) to both dispatch and resume:

```text
Request required native approvals through the supported mechanism; respect reviewer decisions, stop and report a blocker on denial or unavailability, and never bypass or retry a denied operation.
```

- Add only approved task-specific guardrails needed for the selected route, publication or test environment. If any applicable operational requirement is not reliably conveyed by the approved contract, repository instructions or available skills, include the necessary narrow instruction in the prompt before launch; do not silently omit it. No full AC, scope, Decision History, generic skill tutorial or evidence-template copy.
- Delivery route, model and reasoning effort belong in TL execution metadata and actual launch settings, not prompt instructions.

## Tech Lead preflight (not prompt content)

- Verify the task ID/URL, complete current approved revision (including pagination), repo/base, branch/worktree, actual Coder identities, approved environment, risk/constraints, publication grant and selected route. Confirm Coder can read the task through the configured role-specific Notion skill; no fallback to another actor or approval inferred from history.
- Verify the assigned repository, branch and resolved worktree satisfy the configured Coder GitHub skill's publication prerequisites **before implementation** when publish is authorized. An identity check alone does not establish publication readiness. Coder must confirm these checks and use its configured GitHub/Notion skills for authorized operations. Record the applicable requirements in the task's existing Execution/Constraints, not a new gate; no write as a preflight probe.
- Record the route-specific execution boundary: Coder uses native coding tools/terminal in the assigned checkout, not dispatcher or remote-control tools for that checkout. Preserve native approval and sandbox restrictions. A sandbox restriction is not a native reviewer denial; use the supported mechanism only for authorized actions, stop the affected operation on denial/unavailability, and never widen privileges or substitute credentials. Continue only independently authorized work.
- Before assigning tests, verify the actual interpreter, required project imports and approved disposable environment. For Agent Workflow on `COMMANDER_REMOTE`, use the [Commander local verification prerequisites](https://github.com/builacviet/agent-dev-commander/blob/main/docs/guides/local-verification.md) and the approved local entrypoint from the assigned repository root: `python3.11 scripts/verify_local.py --base <approved-base> --head <local-candidate-commit>`. The candidate must be locally committed and clean; do not push to obtain a candidate. The entrypoint verifies a disposable Git snapshot, private Python environment, outside-Git temporary paths and loopback PostgreSQL 16 cluster. Dependency installation and native sandbox/network approvals must be explicitly authorized; no shared environment changes. Use focused checks during implementation; run the required final local checks before publish. Docker-dependent checks remain NOT VERIFIED locally and required hosted CI is separate. Owner-local Worker Runtime E2E is required only where the approved task calls for it. If execution or cleanup is blocked, preserve the reported private attempt directory and reconcile the exact recorded processes with the Tech Lead; never delete a potentially live cluster, use an existing database or retry a denied operation.
- Verify all applicable checks above are present in the Current Execution Contract or other applicable mandatory instructions; if not, use the conditional additions. Follow [AGENTS.md](../../AGENTS.md#finish-and-hand-off) for full-diff self-review, required final checks and exact-HEAD CI, [PR handoff](handoff.md) for evidence, and the [TL SOP](../guides/techlead-operating-procedure.md) for route, start/resume acknowledgement and reconciliation. Do not preload TL documents in Coder context.
