# Controller YAML configuration

The Controller CLI consumes one canonical YAML document through `AppConfig`.
Select exactly one mode; CI and Dispatch resolve their references independently:

```sh
python -m agent_workflow.interfaces.cli.controller .runtime/agent-workflow.yaml --ci-once
python -m agent_workflow.interfaces.cli.controller .runtime/agent-workflow.yaml --ci-watch
python -m agent_workflow.interfaces.cli.controller .runtime/agent-workflow.yaml --once
python -m agent_workflow.interfaces.cli.controller .runtime/agent-workflow.yaml --review-once
python -m agent_workflow.interfaces.cli.controller .runtime/agent-workflow.yaml --watch
```

Copy the tracked `.runtime/agent-workflow.yaml.example` and review its placeholders
before use. JSON Controller configuration is rejected. Worker request/result JSON
and task specifications retain their existing contracts.

The parser uses one safe YAML loader. It rejects unknown fields, duplicate keys,
unsupported versions, arbitrary tags, aliases, recursive structures, inline credentials,
invalid types and invalid references needed by the selected mode. Errors expose
no input values or YAML snippets. Settings and their nested sequences are immutable.
No secret environment inputs, files, Docker metadata or providers are read
or initialized during parsing. CI may retain the inherited sandbox path default
using HOME. This method accepts text; callers own file IO.

YAML owns nonsecret settings. Secrets belong only in explicitly injected process
environment or referenced secret files/credential volumes. `database.env` is fixed
to `PG_RUNTIME_DSN`; its value must pass the existing AppConfig DSN validator.
App credential `env` names reference environment variables containing key-file
paths, never inline keys. There is no implicit `.env` loading or arbitrary
environment override of YAML. Existing `from_env()` behavior remains unchanged.
The CLI rejects missing selected-mode environment references and conflicting
`WFC_CI_GATE_REQUIRED` or `WFC_SANDBOX_STATE_DIR` overrides before resources open.
It resolves only `PG_RUNTIME_DSN` and the selected credential key-file variables.
Unset the legacy overrides for YAML commands; unrelated MCP/admin/webhook
`AppConfig.from_env()` callers retain their existing behavior. Key-file references
are explicit absolute existing PEM paths; Dispatch additionally retains all
physical Worker admission checks. No `.env` is loaded.

CI requires version, system, database, CI settings and its read-only Controller
identity/App credential reference. It does not require Dispatch, agent definitions,
Worker credentials, trusted Git images or Docker. Supplied definitions are always
schema-checked for shape, unique IDs and conflicting identities/credential sources;
only the selected mode's references are resolved. Dispatch independently requires
its own Controller reference and gate setting, an explicit Worker identity, trusted Git image and a dev/code role linked to an
agent with its runtime credential reference. The `dispatch.worker_identity`
reference must have Worker access and a GitHub App credential reference. Identity IDs,
installations, slugs, bot IDs and credential references must be separate. Roles/providers outside that
selection are inert definitions. No role, provider or model is activated here;
existing runtime admission remains authoritative and execution remains explicit
dev/code only.

Credential volumes must use `agent-workflow-codex-auth-<suffix>` names and the
`codex-auth` purpose. These are reference grammar checks only. Runtime admission
still verifies actual Docker volume labels, ownership and contents. Image pins
must be full lowercase `sha256:` IDs and selected agent/trusted Git pins must
differ. Paths use canonical absolute POSIX syntax without traversal, shell/env
expansion, backslashes or mount syntax; this is not filesystem admission.

The complete nonsecret example below uses placeholder identities, models and
image digests, not approved operational values. Replace them through operator
review before use. The tracked YAML example has the same schema as this guide.

```yaml
version: 1
sandbox_state_dir: /var/lib/agent-workflow/sandbox-fences
system:
  repository: builacviet/agent-workflow
  scratch: /srv/agent-workflow/scratch
database:
  env: PG_RUNTIME_DSN
trusted_git:
  image: sha256:1111111111111111111111111111111111111111111111111111111111111111
ci:
  controller_identity: controller
  gate_required: true
identities:
  - id: controller
    app_id: 1001
    installation_id: 2001
    app_slug: example-controller
    bot_id: 3001
    credential: controller-key
    access: read-only
  - id: worker
    app_id: 1002
    installation_id: 2002
    app_slug: example-worker
    bot_id: 3002
    credential: worker-key
    access: worker
  - id: reviewer
    app_id: 1003
    installation_id: 2003
    app_slug: example-reviewer
    bot_id: 3003
    credential: reviewer-key
    access: review
credentials:
  - id: controller-key
    kind: github-app
    env: WFC_CONTROLLER_KEY_FILE
  - id: worker-key
    kind: github-app
    env: WFC_CODER_KEY_FILE
  - id: agent-auth
    kind: agent-auth
    volume: agent-workflow-codex-auth-example
    purpose: codex-auth
  - id: agy-auth
    kind: agent-auth
    volume: agent-workflow-agy-auth-example
    purpose: agy-auth
  - id: reviewer-key
    kind: github-app
    env: WFC_REVIEWER_KEY_FILE
agents:
  - id: coder
    runtime: codex
    provider: openai
    model: operator-selected-model
    effort: medium
    image: sha256:2222222222222222222222222222222222222222222222222222222222222222
    credential: agent-auth
  - id: agy-coder
    runtime: agy
    provider: google
    default_model: gemini-4-hydrogen
    default_effort: medium
    allowed_models:
      - gemini-4-hydrogen
      - gemini-4-helium
      - gemini-4-neon
      - gemini-4-carbon
    image: sha256:3333333333333333333333333333333333333333333333333333333333333333
    credential: agy-auth
roles:
  - id: dev
    phase: code
    agent: coder
    role_instructions: docs/roles/worker-dev.md
    phase_instructions: docs/conventions/engineering-standards.md
  - id: reviewer
    phase: review
    agent: coder
    role_instructions: docs/roles/worker-reviewer.md
    phase_instructions: docs/conventions/engineering-standards.md
dispatch:
  controller_identity: controller
  gate_required: true
  worker_identity: worker
  role: dev
  phase: code
  timeout_seconds: 1800
  tasks:
    - id: EXAMPLE-001
      worktree: /srv/agent-workflow/worktrees/example-001
      write_paths:
        - src
        - docs
      handoff_path: docs/handoff.md
```

For a CI-only document, omit `sandbox_state_dir`, `trusted_git`, `agents`,
`roles`, `dispatch`, the Worker identity and both Worker/agent credential definitions. No environment
values are needed to validate either document. YAML's built-in booleans must be
used for bool fields; numeric IDs must be integers, not strings or booleans.

For Dispatch-only validation, omit `ci`; the explicit `dispatch` Controller
reference and gate setting apply. Missing or invalid references in the selected
section fail; unselected mode references are not resolved. Supplied sections
still undergo strict schema validation.

Each role/phase binding carries `role_instructions` and `phase_instructions`:
canonical relative `.md` references within the version-controlled repository.
The `(id, phase)` pair is unique; bindings for the same role must agree on the
role instruction reference and may select distinct phase instructions and agents.
The example references existing tracked Markdown only to illustrate the contract;
operators must select approved role/phase instructions before execution.
The parser does not read instructions, verify Git tracking, resolve symlinks or
activate a phase. Instruction content and routing remain outside this slice.

Dispatch requires a nonempty explicit task allowlist (`dispatch.tasks`). Each task
has a unique ID and canonical absolute worktree plus nonempty relative
`write_paths` and a relative `handoff_path`. Repository references reject traversal,
absolute/drive/mount syntax, protected credential/control directories and files,
Windows device names, empty components and secret-file extensions. Duplicate task
IDs, worktrees and write paths fail validation. This is lexical validation only;
existing Worker admission still checks linked Git worktrees, canonical physical
paths, links, independent paths and authorization before execution.

Worker containers rely on Docker's built-in seccomp profile, verified at runtime
admission; no custom seccomp profile or digest is configured in YAML.

`sandbox_state_dir` remains the existing AppConfig field, with no second sandbox
setting under system or Dispatch. YAML Dispatch requires it explicitly, rather
than using the legacy default. Parsing checks absolute path syntax only; the
existing `validate_sandbox_state_dir` preflight still owns durable local storage,
permissions, links and physical path checks at composition/runtime admission.
Legacy `from_env()` retains `WFC_SANDBOX_STATE_DIR` and its existing validation
and default. CI-only YAML needs neither task nor sandbox settings.

Gate precedence is explicit: `from_yaml(..., mode=...)` projects only that mode's
`gate_required` into `AppConfig.ci_gate_required`; an unselected section cannot
override it. `from_env()` continues to use `WFC_CI_GATE_REQUIRED` (default `1`),
and YAML parsing never merges that environment flag. These are separate entrypoints; legacy environment overrides are rejected by
the YAML CLI. Shared
review policy remains authoritative: `CI_REPAIR_HANDOFF` always requires
successful exact-HEAD CI even when the configuration flag is false. Dispatch
composition still mandates CI tracking (`require_ci_tracking=True`) regardless
of this flag. Configuration cannot disable either rule. The YAML cutover preserves these rules and existing runtime admission.

During unified `--watch`, CI reconciliation records merged PR closures and their merge commit SHA, then promotes queued tasks whose dependencies are all merged. Each promotion uses the current main head as `base_sha`; eligible queued tasks are selected in task ID order. Tasks with any unmerged dependency remain `QUEUED`. A periodic PR scan recovers missed closure events, while cancellation does not promote dependent tasks. The promotion is persisted with a `TASK_PROMOTED_FROM_QUEUED` event; this does not authorize dispatch beyond the configured task and runtime gates.

## Host (`--watch`) vs Compose (`mcp`/`webhook`/`postgres`) vs `WFC_SECRETS_DIR`

| Surface | Config source | Purpose | Key / secret ownership |
| --- | --- | --- | --- |
| **Host (`--watch`, `--once`, `--review-once`)** | `.runtime/agent-workflow.yaml` + `--env-file .runtime/controller-host.env` | Run CI polling, coder dispatch, and autonomous TL review passes on the host | `PG_RUNTIME_DSN`, `WFC_CONTROLLER_KEY_FILE`, `WFC_CODER_KEY_FILE`, `WFC_REVIEWER_KEY_FILE`, optional `TELEGRAM_*` |
| **Compose (`mcp`, `webhook`, `postgres`)** | `compose.yaml` + `.runtime/controller-{postgres,mcp,webhook}.env` | Always-on PostgreSQL 16 DB, Auth0-protected MCP server, and GitHub webhook ingress | `POSTGRES_*`, `WFC_AUTH0_*`, `WFC_CONTROLLER_INSTALLATION_ID`, optional `TECHLEAD_GITHUB_*` for MCP |
| **`WFC_SECRETS_DIR`** | Host shell / `.env` outside repository | Single host directory holding PEM files and `controller-webhook-secret` | Mounted read-only into Compose (`/run/secrets/*`) or referenced by `WFC_*_KEY_FILE` on host |

### GitHub App bot roles

| Identity (`identities.<id>`) | `access` | Key env var | Role & permissions |
| --- | --- | --- | --- |
| `controller` | `read-only` | `WFC_CONTROLLER_KEY_FILE` | Read-only CI/PR state inspection; never pushes or writes reviews |
| `worker` (Coder) | `worker` | `WFC_CODER_KEY_FILE` | Pushes task branches and opens Draft PRs via `trusted-git` |
| `reviewer` | `review` | `WFC_REVIEWER_KEY_FILE` | Publishes native GitHub PR reviews (`APPROVE`, `REQUEST_CHANGES`, `COMMENT`) during `--review-once` / `--watch` (opt-in; omit or leave `WFC_REVIEWER_KEY_FILE` blank to disable) |
