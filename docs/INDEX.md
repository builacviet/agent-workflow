# Documentation catalog (optional lookup)

Start with [AGENTS.md](../AGENTS.md) and its role routing. This catalog is **not mandatory onboarding** and does not grant authority. The role instructions define mandatory reading. Current merged source/tests and the approved PostgreSQL Task DB contract (via Auth0 CIMD MCP) establish actual behavior and authorization; target designs and historical records do not establish current deployment, approvals or execution rights.

Status is expressed by each section. Reference documents that mix current and older material must be checked against the current source before use. Retain only useful current/reference/target documents and historical records with remaining decision or consumer value. Removed POC/SQLite and completed task/evidence records remain in [the pinned pre-cleanup Git tree](https://github.com/builacviet/agent-workflow/tree/009755074e625f9a9866c125fe1dd5ba0742ad7f/docs); do not use historical instructions as active.

## Active — canonical execution and engineering rules

| Path | Purpose | When to read |
| --- | --- | --- |
| [`AGENTS.md`](../AGENTS.md) | Common authority, risk, security and role routing | All execution modes |
| [`docs/roles/tech-lead.md`](roles/tech-lead.md) | Planning, delivery, review, blocker and handoff rules | Interactive Tech Lead; before work |
| [`docs/roles/worker-dev.md`](roles/worker-dev.md) | Autonomous dev worker instructions | Worker JSON task execution |
| [`docs/roles/worker-reviewer.md`](roles/worker-reviewer.md) | Autonomous reviewer instructions | Worker Evidence Bundle review |
| [`docs/roles/coder.md`](roles/coder.md) | Implementation, verification and publication rules | Manual Coder fallback; before work |
| [`docs/architecture.md`](architecture.md) | As-built architecture (PostgreSQL Task DB, multi-runtime workers, Compose, CI) and remaining targets | Both roles before plan, code or review |
| [`docs/conventions/engineering-standards.md`](conventions/engineering-standards.md) | Common engineering baseline and layer/validation rules | Both roles before plan, code or review |
| [`docs/conventions/postgresql.md`](conventions/postgresql.md) | ORM/DTO, Reader/Repository/UoW, transaction and lock rules | When database changes are affected |
| [`docs/tech-lead-review-policy.md`](tech-lead-review-policy.md) | Interactive/manual review rounds, verdicts and evidence | Interactive TL review and manual Coder follow-up |

## Reference — read only when needed

| Path | Purpose | When to read |
| --- | --- | --- |
| [`README.md`](../README.md) | Project purpose, DEVELOPMENT vs product and entrypoints | Both roles on cold start |
| [`docs/INDEX.md`](INDEX.md) | Documentation catalog | Find a relevant document |
| [`docs/templates/agent-task-contract.md`](templates/agent-task-contract.md) | Task fields, revision and execution environment | TL task authoring/amendment |
| [`docs/templates/coder-assignment.md`](templates/coder-assignment.md) | Dispatch/resume prompt forms | TL launch/resume |
| [`docs/templates/tl-review-checklist.md`](templates/tl-review-checklist.md) | Exact-HEAD technical review checks | TL PR review |
| [`docs/templates/handoff.md`](templates/handoff.md) | Draft PR evidence format | Coder publication; TL review |
| [`docs/guides/techlead-operating-procedure.md`](guides/techlead-operating-procedure.md) | Compatibility entrypoint and section links to roles/tech-lead.md | Old inbound links only |
| [`docs/handoff.md`](handoff.md) | Compatibility entrypoint to handoff template and archive | Old inbound links only |
| [`docs/guides/local-worktrees.md`](guides/local-worktrees.md) | Manual isolated Git worktrees | Worktree setup |
| [`docs/guides/manual-development-fallback.md`](guides/manual-development-fallback.md) | 4-step manual fallback workflow, current model/tier & `routing_matrix` guidance, and `error_code` diagnostics | Explicit manual DEVELOPMENT fallback outside `--watch` |
| [`docs/guides/controller-configuration.md`](guides/controller-configuration.md) | Controller YAML/configuration guide | Configuration work |
| [`docs/guides/dispatch-recovery.md`](guides/dispatch-recovery.md) | Uncertain dispatch recovery and historical evidence | Recovery; verify current source |
| [`docs/guides/mcp-techlead-integrations.md`](guides/mcp-techlead-integrations.md) | Tech Lead integration and identity guidance | Connector setup/troubleshooting |
| [`docs/guides/postgres-alembic.md`](guides/postgres-alembic.md) | Migration boundary and historical design | Approved schema/migration work |
| [`docs/guides/observability.md`](guides/observability.md) | Opt-in local Grafana, Loki, Alloy and Prometheus stack, dashboard and example queries | Observability setup or log/metric exploration |
| [`docs/guides/postgres-connection.md`](guides/postgres-connection.md) | Current R2 PostgreSQL connection boundary | Connection/Session work |
| [`docs/guides/postgres-development.md`](guides/postgres-development.md) | Disposable PG16 development environment | Approved local DB tests |
| [`docs/guides/worker-runtime-e2e.md`](guides/worker-runtime-e2e.md) | Owner-local runtime verification | Explicit E2E acceptance |
| [`docs/architecture/worker-runtime-plugins.md`](architecture/worker-runtime-plugins.md) | Multi-runtime plugin contract (`codex`, `gemini`, `agy`, `trusted-git`) and targets | Runtime-related task; distinguish current from target |
| [`.runtime/README.md`](../.runtime/README.md) | Local runtime config inventory (`.runtime/agent-workflow.yaml`, PostgreSQL Compose, worker Dockerfiles) | Approved environment/configuration work |
| [`docs/auth0-oauth.md`](auth0-oauth.md) | Auth0 OAuth isolated MCP operator runbook (POC context) | OAuth investigation only; verify current applicability before operation |
| [`docs/adr/AW-001-clean-architecture-governance.md`](adr/AW-001-clean-architecture-governance.md) | Architecture decision and governance rationale | When a decision needs its original rationale |

## Target Design — not proof of implemented behavior

| Path | Purpose | When to read |
| --- | --- | --- |
| [`docs/architecture/r2-clean-architecture-blueprint.md`](architecture/r2-clean-architecture-blueprint.md) | R2 target blueprint; partially implemented | Authorized architecture change |
| [`docs/architecture/r2-quality-gates-and-tests.md`](architecture/r2-quality-gates-and-tests.md) | Target five-gate quality/observability contract | Authorized quality-gate design |
| [`docs/v1-scope-and-gates.md`](v1-scope-and-gates.md) | Product scope and planning/QC/reviewer gate design | Product design task only |
| [`docs/v1-visual-flows.md`](v1-visual-flows.md) | Product architecture and workflow diagrams | Product design task only |
| [`docs/templates/master-test-plan.md`](templates/master-test-plan.md) | Future product pre-code QC planning artifact | Product QC design/authorized use only |
| [`docs/templates/mtp-execution-report.md`](templates/mtp-execution-report.md) | Future product post-code QC evidence artifact | Product QC design/authorized use only |

## Historical — evidence, not current instructions

| Path | Purpose | When to read |
| --- | --- | --- |
| [`docs/adr/CL-12-architecture.md`](adr/CL-12-architecture.md) | Consolidated earlier architecture decision/handoff | Trace previous design decisions |
| [`docs/adr/CL-12-deployment.md`](adr/CL-12-deployment.md) | Earlier platform/deployment decision | Trace earlier deployment constraints |
| [`docs/adr/CL-12-executor-security.md`](adr/CL-12-executor-security.md) | Earlier executor/security decisions with superseded candidates | Trace security decision history |
| [`docs/adr/CL-12-lifecycle-reconciliation.md`](adr/CL-12-lifecycle-reconciliation.md) | Earlier proposed lifecycle contract | Trace prior lifecycle design |
| [`docs/my-wfc.md`](my-wfc.md) | Retired POC compatibility reference | Historical audit only |
| [`docs/tasks/TASK-001.md`](tasks/TASK-001.md) | Original synthetic example task | Historical fixture/reference; preserve path |
| [`docs/tasks/V1-01.md`](tasks/V1-01.md) | Environment/credentials readiness spike | Historical task evidence |
| [`docs/tasks/V1-12-owner-reject-uat.md`](tasks/V1-12-owner-reject-uat.md) | Dated planning round-trip integration UAT | Historical task/UAT record |
| [`src/agent_workflow/resources/TASK-001-reference.md`](../src/agent_workflow/resources/TASK-001-reference.md) | Packaged synthetic reference task | Runtime fixture only; preserve unchanged |

For task authorization and status use the PostgreSQL Task DB via Auth0 CIMD MCP (`create_task`, `update_task`, `list_tasks`, `reopen_blocked_task`); for implementation, CI and exact-HEAD review use GitHub. Do not maintain duplicate status snapshots here.
