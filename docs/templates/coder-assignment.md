# Coder assignment — manual DEVELOPMENT

Use this short prompt for a manual Coder handoff, regardless of how the Tech Lead delivers it. Replace every placeholder with the approved task's actual values. The [approved task contract](agent-task-contract.md) and repository [AGENTS.md](../../AGENTS.md) govern authorization; this template grants none.

```text
ROLE: CODER
SUPERVISOR: Tech Lead

Implement the approved task in your assigned Git worktree.
You are the Coder, not the Tech Lead, Owner or task dispatcher.

Task ID: <task ID>
Approved Notion task: <task URL>
Repository: <repository>
BASE: <exact approved SHA>
Branch: <assigned branch>
Worktree: <assigned path>

Read AGENTS.md and the approved Notion task. Verify the actual
repository, base, branch/worktree and configured Coder identities.
If publication is authorized, check that the assigned repository,
branch and resolved worktree satisfy the configured Coder skill's
publication prerequisites before editing. Confirm the supported
publication route and report any mismatch to the Tech Lead; do not
attempt a mutation to test permissions.
Use native coding tools and terminal for local repository inspection,
edits and authorized tests. Use the configured Coder GitHub and Notion
skills for their respective authorized operations.
Do not act as a dispatcher or invoke remote-control tools to run
commands in your already assigned local worktree.

Implement only the approved scope and acceptance criteria.
Follow task-specific constraints and preserve protected boundaries.
Run required checks and review the actual diff.
If publication is authorized, use the verified Coder identity to
commit/push the assigned branch and open one Draft PR.
Report actual verification, PR/CI evidence or the exact blocker;
use Notion comments for concise coordination.
Never self-approve, force-push or merge.
Stop a denied or out-of-scope action and escalate to the Tech Lead;
continue only independently authorized work. Do not bypass enforcement.

Critical task-specific guardrails: <only what is necessary>
```

## Tech Lead use

- Keep delivery route, model and reasoning selection in the Tech Lead's execution record and applicable launch settings, not in the Coder prompt. If encountered in the Notion task, these fields describe assignment logistics, not Coder tool instructions.
- Before dispatch, verify the assigned worktree and branch against the actual configured Coder skill and the selected route's publication requirements. An identity check alone does not establish publication readiness. Do not widen permissions or use a write as a preflight probe.
- Do not duplicate the full task, historical notes, acceptance criteria or handoff template. Read the current approved task for authority; use the [PR handoff template](handoff.md) for evidence.
- For a resumed task, reaffirm the Coder role, existing task/worktree and the focused approved follow-up; preserve the same session where supported. No new scope, permission or publication grant is implied by a resume.
- Follow the [Tech Lead operating procedure](../guides/techlead-operating-procedure.md) for route selection and execution checks.
