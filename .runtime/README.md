# Local runtime configuration — Agent Workflow V1

> **Scope clarification (R2-CLEAN-08C):** The host Controller CLI consumes canonical YAML and PostgreSQL for CI and Dispatch. Root `compose.yaml` and service environment templates still contain legacy SQLite configuration; coordinated cleanup belongs to 08D. This is not evidence of live deployment or completed service migration. The local admin CLI retains its separate validated `PG_RUNTIME_DSN`; see [PostgreSQL runtime guide](../docs/guides/postgres-connection.md) and [as-built architecture](../docs/architecture.md). Actual ignored configuration and credentials remain operator-owned.

This directory holds **operator-owned configuration**, not just environment variables.
Only active templates (`*.example`) and this inventory are committed to Git.
Actual `.env`, `.yaml`, legacy `.json`, PEM, keys and tokens are local-only.

- `.runtime/`: local process and Compose configuration (`.env` for service environment variables, `.yaml` for structured Controller options)
- `.secret/`: GitHub App private keys, webhook HMAC secret, and other local secret files; never paste or commit them
- `data/controller/`: shared SQLite file for the local Controller stack; never commit it

## Files and owners

| Template (tracked) | Local file (ignored) | Owner / purpose | Required by |
| --- | --- | --- | --- |
| `controller-postgres.env.example` | `controller-postgres.env` | PostgreSQL 16 credentials (`POSTGRES_DB/USER/PASSWORD`) | `compose.yaml` |
| `controller-mcp.env.example` | `controller-mcp.env` | MCP process auth (Auth0 default) and `PG_RUNTIME_DSN` | `compose.yaml` |
| `controller-webhook.env.example` | `controller-webhook.env` | Ingress validation: Controller GitHub App installation ID | `compose.yaml` |
| `agent-workflow.yaml.example` | `agent-workflow.yaml` | Host Controller canonical nonsecret settings and credential references | `--ci-once` / `--ci-watch` / `--once` |
| `ngrok.env.example` | `ngrok.env` | ngrok authtoken | `compose.yaml` |

`mcp-auth0.env.example` duplicated the Auth0 section already maintained in
`controller-mcp.env.example`. The older standalone POC template `mcp.env.example`
and the old standalone POC Compose definition were removed. The former
`compose.controller.yaml` is now the sole root `compose.yaml` for V1. Keep one
MCP auth template for the Controller stack.

## Host Controller YAML (R2-CLEAN-08C)

Use the single tracked `agent-workflow.yaml.example` as a starting point for
the ignored local `agent-workflow.yaml`. Copy only if the destination does not
exist. All sample identities, models, paths and image digests are illustrative
placeholders, not operational approvals. Review and replace them locally.
The old Controller JSON examples are retired; the CLI rejects JSON config.
Worker request/result JSON contracts are unchanged.

Supply `PG_RUNTIME_DSN` and the selected GitHub App key-file environment
references explicitly. The sample names `EXAMPLE_CONTROLLER_KEY_FILE` and
`EXAMPLE_WORKER_KEY_FILE`; values must be absolute existing PEM paths.
Never put DSNs, keys or tokens into YAML. There is no implicit `.env` loading.
Unset `WFC_CI_GATE_REQUIRED` and `WFC_SANDBOX_STATE_DIR` for YAML Controller
commands; legacy environment overrides are rejected. Other
`AppConfig.from_env()` callers retain existing behavior.

After operator review and authorization, select one mode:

```sh
python -m agent_workflow.interfaces.cli.controller .runtime/agent-workflow.yaml --ci-once
python -m agent_workflow.interfaces.cli.controller .runtime/agent-workflow.yaml --ci-watch
python -m agent_workflow.interfaces.cli.controller .runtime/agent-workflow.yaml --once
```

CI-only resolves only the database and read-only Controller identity; it does
not require Worker credentials, Docker, task allowlists or sandbox admission.
See the [Controller YAML guide](../docs/guides/controller-configuration.md) for
the CI-only subset, schema and gate precedence. Dispatch requires explicit
task allowlists, distinct approved image IDs, credential volume and seccomp
references, and a durable local sandbox-state path. Existing physical admission
and authorization remain mandatory; no new role or provider is activated.

### Explicit Worker GitHub App identity

Configure the Worker identity with operator-approved `app_id`,
`installation_id`, `app_slug` (without `[bot]`) and positive integer `bot_id`
(the GitHub bot user ID, not the App or installation ID). The selected agent's
`identity_ref` must equal `dispatch.worker_identity`. Keep the referenced Worker
PEM physically separate from the Controller PEM. Trusted Git continues to
verify App, installation and bot before Prepare and Publish, and Draft PR
creator attribution. Missing, invalid or mismatched references fail closed.
Do not overwrite actual operator files; this sample does not authorize deployment.

## Naming rules (current API contract)

A file name has the form `<stack>-<service>.<format>` for Controller-stack
components; `agent-workflow.yaml` is the canonical host Controller configuration
for both execution modes. The legacy standalone MCP POC Compose stack has been retired. The V1 Controller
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
| `WFC_CI_GATE_REQUIRED` | Legacy gate setting; YAML Controller uses selected mode's `gate_required` | Non-YAML `AppConfig.from_env()` callers |
| `WFC_SANDBOX_STATE_DIR` | Legacy sandbox-state setting; YAML Dispatch uses explicit `sandbox_state_dir` | Non-YAML `AppConfig.from_env()` callers |
| `NGROK_AUTHTOKEN` | ngrok's own named authtoken variable (not a WFC credential) | Operator, `ngrok.env` |
| `NGROK_DOMAIN` | Optional Compose hostname override (external to service env files) | Shell / Compose project `.env` |

`agent-workflow.yaml` owns structured settings. Its `database.env` references
`PG_RUNTIME_DSN`; credential definitions name explicit key-file environment
variables. See the Controller YAML guide for the selected-mode contract.

## Safe setup and migration

1. Use `compose.yaml` for the V1 stack. The old POC Compose definition and `.runtime/mcp.env.example` were removed; the root `compose.yaml` now defines the V1 stack.
2. Copy missing templates only. **Never overwrite a working ignored local configuration file** when pulling from Git.
3. For the Controller MCP, restore the existing verified Auth0 values in `controller-mcp.env`; **do not** change to static Bearer merely because the starter file was blank.
4. Keep the Controller App's **PEM** and **webhook secret** under `.secret/`, distinct from the Worker App.
5. Check `docker compose -f compose.yaml config --quiet`, then restart only services whose configuration was intentionally changed.
6. To check auth, test `/mcp` with a real OAuth request and no credentials (expected 401 in Auth0 mode); never rely on a GET 400/406 alone.


## Sandbox state directory (R1-03)

Set YAML Dispatch `sandbox_state_dir` explicitly to the existing private,
persistent, absolute POSIX **local** directory. Retain its contents across
restarts; do not store it inside a disposable worktree or ephemeral container
layer. CI-only does not require it. Legacy non-YAML `AppConfig.from_env()`
callers still recognize `WFC_SANDBOX_STATE_DIR`, defaulting to
`~/.agent-workflow/sandbox-fences` for the current process user. Changing
HOME/service identity can hide previous records. Do not use that environment
override with the YAML Controller.

Windows permits fixed local drives only; it rejects UNC shares, mapped network/removable drives, device paths, symlink/junction/reparse redirection and ambiguous path components. Linux uses the current mount namespace to reject known remote, virtual share, volatile and unknown filesystems (NFS, CIFS, 9p, tmpfs, etc.). The validation checks the directory at startup; it **cannot** defend against a privileged actor remounting or swapping parents afterward. Keep directory parents under trusted host ownership/ACLs.

Do not delete, rename or copy unresolved legacy SQLite fences to bypass a blocked startup. Review the [Phase 3.1 recovery procedure](https://github.com/builacviet/agent-workflow/blob/009755074e625f9a9866c125fe1dd5ba0742ad7f/docs/phase-3.1.md) and the [dispatch recovery matrix](../docs/guides/dispatch-recovery.md) before a cutover. The new implementation cannot infer unknown old SQLite locations from a PostgreSQL DSN.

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
