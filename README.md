# Agent Workflow

Agent Workflow is an approval-gated AI software-development workflow engine. Its goal is to coordinate an approved task from assignment through isolated agent execution, verification, review and human-controlled merge, with durable state and traceable evidence. It is not an autonomous deployment or auto-merge system.

## Two distinct workflows

| Context | Purpose |
| --- | --- |
| Manual DEVELOPMENT | The human Owner and ChatGPT Tech Lead develop this repository with Codex Coder. PostgreSQL Task DB (via Auth0 CIMD MCP) holds approved task contracts; GitHub holds code, CI and review evidence. The Commander is an optional manual execution route. Follow [AGENTS.md](AGENTS.md) and the assigned development role. |
| Agent Workflow product | The workflow engine owns task, dispatch, CI and review state. Controller/Worker execute authorized stages; product agent roles, provider routing, planning/QC and human gates follow the separate [V1 product scope](docs/v1-scope-and-gates.md). Notion and Commander are not mandatory product dependencies. Target behavior is not proof of implementation or deployment. |

## Current source and direction

- Python 3.11+ package `agent_workflow`, organized around Domain, Application, Infrastructure, Composition and Interfaces.
- PostgreSQL-only persistence, SQLAlchemy and Alembic. SQLite and old source namespaces are retired.
- MCP and CLI interfaces, typed Controller YAML/AppConfig, mode-specific dependency wiring, GitHub CI reconciliation and webhook handling.
- Worker runtime adapter contracts for Codex, Gemini CLI and agy; trusted Git Prepare/Publish stays separated from isolated Code/Test. Preserve credential and workflow DB boundaries.
- Further provider/role/phase expansion and remaining product gates are target work. Consult the approved backlog and current source rather than treating old ADRs as implemented features.

[Architecture](docs/architecture.md) is the current source/target map. [Worker runtime contract](docs/architecture/worker-runtime-plugins.md) and [V1 scope](docs/v1-scope-and-gates.md) are detailed references. Actual production activation and real external E2E are not established by these documents.

## Start here

For a new DEVELOPMENT agent: read [AGENTS.md](AGENTS.md) first to establish authority and role, then this overview, the assigned role and its mandatory technical references. Do not preload the entire [documentation catalog](docs/INDEX.md). Current task authorization lives in PostgreSQL Task DB; do not infer task or write rights from README.

## Development and verification

Use the task-approved isolated worktree and environment. Python extras are `mcp`, `test`, `postgres` and `quality`; see [pyproject.toml](pyproject.toml). Follow the applicable development role for dependency installation, local verification and publication. The repository provides [local candidate verification](scripts/verify_local.py) and [hosted CI](.github/workflows/v1-ci.yml). Local check results and hosted CI are distinct.

| Need | Reference |
| --- | --- |
| Local worktree | [Manual worktrees](docs/guides/local-worktrees.md) |
| PostgreSQL 16 and migrations | [Development database](docs/guides/postgres-development.md), [connection guide](docs/guides/postgres-connection.md), [Alembic](docs/guides/postgres-alembic.md) |
| Controller and runtime configuration | [Controller guide](docs/guides/controller-configuration.md), [runtime inventory](.runtime/README.md) |
| MCP / integration | [Tech Lead integrations](docs/guides/mcp-techlead-integrations.md), [Auth0 reference](docs/auth0-oauth.md) (POC context; verify current applicability) |
| Recovery / Owner-local E2E | [Dispatch recovery](docs/guides/dispatch-recovery.md), [worker runtime verification](docs/guides/worker-runtime-e2e.md) |
| Observability | [Local Grafana, Loki, Alloy and Prometheus guide](docs/guides/observability.md) |

Canonical entrypoints: `agent_workflow.interfaces.cli.admin`, `agent_workflow.interfaces.cli.controller`, `agent_workflow.interfaces.mcp.server`, and `agent_workflow.interfaces.webhook.server`. Admin operations require approved disposable PostgreSQL and separately applied migrations; no implicit schema creation or SQLite fallback. Do not run seed/reset or activate services, public tunnels, shared databases or real external effects without applicable Owner authorization. Root Compose defines the PostgreSQL 16, MCP and webhook stack; its existence is not evidence of verified production deployment. See the architecture and runtime guides for current boundaries.

Historical POC, migration and completed task evidence remains in Git history; synthetic TASK-001 references are fixtures, not live tasks. The README describes the project, not execution permission or current task status.

## Setup, Docker Build & Redeploy

Quick-reference commands for the local Owner environment (run from the repo root after ensuring `.runtime/*.env` and required secrets are configured; see the guides above for details).

```powershell
# 1. Start full control-plane + Web Admin stack (postgres, mcp, webhook, router, admin-api, admin-ui)
docker compose -f compose.yaml -f compose.admin.yaml --profile admin up -d --build

# 2. Redeploy only MCP + Admin API after merging backend/MCP changes
docker compose -f compose.yaml -f compose.admin.yaml --profile admin up -d --build --no-deps mcp admin-api

# 3. Redeploy only Web Admin UI after frontend/ changes
docker compose -f compose.yaml -f compose.admin.yaml --profile admin up -d --build --no-deps admin-ui

# 4. Redeploy only GitHub webhook receiver after webhook changes
docker compose -f compose.yaml up -d --build --no-deps webhook

# 5. Rebuild trusted Git worker image after src/agent_workflow/workers/trusted_git/ changes
docker build -f docker/trusted-git.Dockerfile -t agent-workflow-trusted-git:latest .

# 6. Apply Alembic migrations (requires PG_RUNTIME_DSN / configured Postgres)
python -m alembic -c alembic.ini upgrade head

# 7. Run architecture & test-layout policy gates locally
python -m pytest -q tests/policy
```

Notes:
- Keep `wf-teamlead.pem` bind mount configured for `mcp` if `tl_github_*` review tools are needed (see [Tech Lead integrations](docs/guides/mcp-techlead-integrations.md)).
- The Host Controller (`--watch`) runs directly from the local checkout, so `git pull` picks up Controller changes without rebuilding Docker images.
