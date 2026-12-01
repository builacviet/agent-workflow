# Local runtime configuration — Agent Workflow V1

> **Scope clarification (2026-11-20):** These templates primarily document the tracked **legacy local Controller/Compose stack**; root `compose.yaml` still contains SQLite state paths. They are not evidence that merged PostgreSQL-first Task/Review/admin code has been deployed or that the complete Controller/Worker stack has switched databases. The R2 local admin CLI uses a separate validated `PG_RUNTIME_DSN` and never reads `WFC_DB_PATH`; see [PostgreSQL runtime guide](../docs/guides/postgres-connection.md) and [as-built architecture](../docs/architecture.md). Treat actual ignored env/credential contents as operator-owned and never copy them into Git.

This directory holds **operator-owned configuration**, not just environment variables.
Only active templates (`*.example`) and this inventory are committed to Git.
Actual `.env`, `.json`, PEM, keys and tokens are local-only.

- `.runtime/`: local process and Compose configuration (`.env` for environment variables, `.json` for structured Controller options)
- `.secret/`: GitHub App private keys, webhook HMAC secret, and other local secret files; never paste or commit them
- `data/controller/`: shared SQLite file for the local Controller stack; never commit it

## Files and owners

| Template (tracked) | Local file (ignored) | Owner / purpose | Required by |
| --- | --- | --- | --- |
| `controller-mcp.env.example` | `controller-mcp.env` | MCP process auth (Auth0 default for this stack) | `compose.yaml` |
| `controller-webhook.env.example` | `controller-webhook.env` | Ingress validation: Controller GitHub App installation ID | `compose.yaml` |
| `controller-ci.json.example` | `controller-ci.json` | Host CI-only watcher: Controller read-only App ID, installation, PEM, DB | `--ci-once` / `--ci-watch` |
| `controller.json.example` | `controller.json` | **Separate** full Coder-dispatch Controller config; not used in V1-03C CI-only smoke | Full Controller |
| `ngrok.env.example` | `ngrok.env` | ngrok authtoken | `compose.yaml` |

`mcp-auth0.env.example` duplicated the Auth0 section already maintained in
`controller-mcp.env.example`. The older standalone POC template `mcp.env.example`
and the old standalone POC Compose definition were removed. The former
`compose.controller.yaml` is now the sole root `compose.yaml` for V1. Keep one
MCP auth template for the Controller stack.

Do not mistake the two Controllers: `controller-ci.json` runs **only**
trusted CI reconciliation on the host; `controller.json` configures the full
Codex dispatch worker path, with a different credential and additional options.

### Explicit Worker GitHub App identity (CLEAN-07C3F1)

Before starting full PostgreSQL dispatch, the operator must update the ignored
local `controller.json` with the Worker App's actual `app_id`, `installation_id`,
`app_slug` (without the `[bot]` suffix) and positive integer `bot_id` (the numeric
GitHub user ID of that App's bot, not the App or installation ID). The example
values are placeholders, not defaults or authorized identities. Keep the
existing Worker `pem` separate from the Controller App credential. Missing,
invalid or mismatched identity fails closed; Trusted Git verifies the App,
installation and bot before Prepare and Publish work and verifies Draft PR
creator attribution. Do not copy real configuration or keys into Git. Update
only the ignored operator-owned file; do not overwrite it with the example.
This note does not authorize deployment or complete the legacy Controller/Compose
configuration migration; that remains a separate cleanup.


## Naming rules (current API contract)

A file name has the form `<stack>-<service>.<format>` for Controller-stack
components; `controller-ci.json` and `controller.json` distinguish the two
Controller execution modes. The legacy standalone MCP POC Compose stack has been retired. The V1 Controller
stack is the only supported root `compose.yaml` entrypoint. The root Compose project now uses
`name: agent-workflow`. Before the first start under the new name, stop and
remove the old project's containers and network with
`docker compose -p my-wfc-phase31 --profile tunnel -f compose.yaml down`
from the repository root. Do not use `-v` or delete bind-mounted data.
Check the old project is stopped before starting the new one to avoid port
and subnet conflicts. The separate `agent-workflow-pg-dev` project and
its PostgreSQL volume are unchanged.

Existing Python and Compose code uses a `WFC_` prefix as a **legacy environment
namespace**, not a security or protocol requirement. It avoids collisions in
shared host process environments. **Do not remove it only in the local files:**
that would make the running code ignore the setting. A separate coordinated
migration can introduce cleaner service-local names, tests, backward-compatible
aliases, and deprecation before deleting the old names.

| Existing key / config | What it actually means | Supplied by |
| --- | --- | --- |
| `WFC_AUTH_MODE` | MCP authentication mode (`auth0` or explicit legacy `bearer`) | Operator, `controller-mcp.env` |
| `WFC_AUTH0_ISSUER` | Auth0 tenant HTTPS issuer | Operator, `controller-mcp.env` |
| `WFC_AUTH0_ALLOWED_SUB` | Exact allowed Auth0 user subject | Operator, `controller-mcp.env` |
| `WFC_OAUTH_EXPECTED_CLIENT_ID` | Exact trusted OAuth / ChatGPT CIMD client identity URL | Operator, `controller-mcp.env` |
| `WFC_AUTH0_SCOPE` | Required scope (normally `wfc:workflow`) | `controller-mcp.env` |
| `WFC_AUTH0_DIAGNOSTICS` | Temporary diagnostic messages; keep off normally | `controller-mcp.env` |
| `WFC_AUTH_TOKEN`, `WFC_REVIEWER_ID` | Legacy static Bearer credentials; **not used in Auth0 mode** | Legacy-only operator configuration |
| `WFC_CONTROLLER_INSTALLATION_ID` | Read-only Controller **GitHub App installation ID**, not App ID | `controller-webhook.env` |
| `WFC_WEBHOOK_DB_PATH`, `WFC_WEBHOOK_SECRET_FILE`, `WFC_WEBHOOK_PORT` | Webhook receiver database, HMAC secret path, listening port | Compose, not operator env file |
| `WFC_DB_PATH`, `WFC_MCP_HOST`, `WFC_PUBLIC_HOST` | MCP database path, bind host, externally allowed host | Compose for the Controller stack |
| `WFC_CI_GATE_REQUIRED` | Explicit gate requiring trusted exact-HEAD CI for reviewer workflow | All relevant trusted processes |
| `WFC_SANDBOX_STATE_DIR` | Stable local directory for sandbox fence, Docker endpoint and recovery records; independent of database | Trusted host Controller environment only |
| `NGROK_AUTHTOKEN` | ngrok's own named authtoken variable (not a WFC credential) | Operator, `ngrok.env` |
| `NGROK_DOMAIN` | Optional Compose hostname override (external to service env files) | Shell / Compose project `.env` |

`controller-ci.json` uses **JSON field names** such as `database`,
`controller_github_app.app_id`, `installation_id` and `pem`. These are
not environment variables and therefore do not use `WFC_`.

## Safe setup and migration

1. Use `compose.yaml` for the V1 stack. The old POC Compose definition and `.runtime/mcp.env.example` were removed; the root `compose.yaml` now defines the V1 stack.
2. Copy missing templates only. **Never overwrite a working ignored local env file** when pulling from Git.
3. For the Controller MCP, restore the existing verified Auth0 values in `controller-mcp.env`; **do not** change to static Bearer merely because the starter file was blank.
4. Keep the Controller App's **PEM** and **webhook secret** under `.secret/`, distinct from the Worker App.
5. Check `docker compose -f compose.yaml config --quiet`, then restart only services whose configuration was intentionally changed.
6. To check auth, test `/mcp` with a real OAuth request and no credentials (expected 401 in Auth0 mode); never rely on a GET 400/406 alone.


## Sandbox state directory (R1-03)

Set `WFC_SANDBOX_STATE_DIR` for the trusted host Controller to a private, persistent, absolute **local** directory. Unset means `~/.agent-workflow/sandbox-fences` for the **current process user**, so changing HOME/service identity can change the default and hide previous records. Pin the explicit value for operations and retain its contents across restarts. Do not store it inside a disposable worktree or ephemeral container layer.

Windows permits fixed local drives only; it rejects UNC shares, mapped network/removable drives, device paths, symlink/junction/reparse redirection and ambiguous path components. Linux uses the current mount namespace to reject known remote, virtual share, volatile and unknown filesystems (NFS, CIFS, 9p, tmpfs, etc.). The validation checks the directory at startup; it **cannot** defend against a privileged actor remounting or swapping parents afterward. Keep directory parents under trusted host ownership/ACLs.

Do not delete, rename or copy unresolved legacy SQLite fences to bypass a blocked startup. Review the [Phase 3.1 recovery procedure](../docs/phase-3.1.md) and the [dispatch recovery matrix](../docs/guides/dispatch-recovery.md) before a cutover. The new implementation cannot infer unknown old SQLite locations from a PostgreSQL DSN.

## Optional Tech Lead identities

`controller-mcp.env.example` is also the single template for all seven
`TECHLEAD_*` settings. The Owner alone maintains the ignored real env file;
do not overwrite it from the template. Keep the existing Auth0 configuration.
GitHub and Notion provider permissions determine which resources are accessible.
Tech Lead credentials live outside the checkout at
`D:\WORK\secrets\agent-workflow`, separate from Controller/Worker credentials.

The two MCP mounts in `compose.yaml` are intentionally commented so default
startup and CI require no Tech Lead files. Activation is an Owner-only local
YAML edit, never committed or pushed. Follow the
[activation procedure](../docs/guides/mcp-techlead-integrations.md#owner-local-activation)
for host interpolation, UID 10001 access checks and pull/reapply handling.
