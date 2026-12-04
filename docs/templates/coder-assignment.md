# Coder assignment — manual DEVELOPMENT

These English templates start or resume an authorized task; they do not grant authority. [AGENTS.md](../../AGENTS.md) and the approved [Current Execution Contract](agent-task-contract.md) govern execution. Replace all placeholders with verified values.

## Dispatch

```text
ROLE: CODER
Task: <task_id>
Notion: <task_url>

Read AGENTS.md first and follow its Coder instructions.
Read and execute the approved Current Execution Contract in Notion.
```

## Resume

```text
ROLE: CODER
Task: <task_id>

Resume the existing task.
Read the current approved Current Execution Contract and address:
<approved follow-up or native GitHub review permalink and exact reviewed SHA>
```

Use the existing session, repository and worktree; reconcile current revision, HEAD and the approved follow-up. Include the Notion URL or revision if needed to identify the current contract unambiguously. A native review permalink and exact reviewed SHA route Coder to the installed native review read commands; they are technical evidence, not new scope or approval. Do not copy findings into the prompt. Resume never grants additional permissions.

## Conditional additions

- Include repository, exact BASE, branch/worktree, revision or verification environment only where needed to identify or cross-check the assignment, or when the launch context/current contract cannot otherwise convey them reliably. Do not dispatch if required authority or environment is missing or conflicting; additional text cannot create authority.
- For `COMMANDER_REMOTE`, append the native-approval instruction required by the [Commander runbook](https://github.com/builacviet/agent-dev-commander/blob/main/docs/guides/commander-dispatch.md) to both dispatch and resume:

```text
Request required native approvals through the supported mechanism; respect reviewer decisions, stop and report a blocker on denial or unavailability, and never bypass or retry a denied operation.
```

- Add only approved task-specific guardrails needed for the selected route, publication or test environment. If any applicable operational requirement is not reliably conveyed by the approved contract, repository instructions or available skills, include the necessary narrow instruction in the prompt before launch; do not silently omit it. No full AC, scope, Decision History, generic skill tutorial or evidence-template copy.
- Delivery route, model and reasoning effort belong in TL execution metadata and actual launch settings, not prompt instructions.

## Tech Lead preflight (not prompt content)

See [canonical TL preflight](../roles/team-lead.md#tech-lead-preflight-not-prompt-content).
