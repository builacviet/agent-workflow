# Controller configuration foundation

R2-CLEAN-08B adds `AppConfig.from_yaml(text, mode="ci" | "dispatch")` as a
nonsecret configuration contract. The current CLI still consumes its existing
JSON configuration and explicit environment settings. YAML does not become an
active Controller input until the separately approved 08C cutover.

The parser uses one safe YAML loader. It rejects unknown fields, duplicate keys,
unsupported versions, arbitrary tags, aliases, recursive structures, inline credentials,
invalid types and invalid references needed by the selected mode. Errors expose
no input values or YAML snippets. Settings and their nested sequences are immutable.
No secret environment inputs, files, Docker metadata or providers are read
or initialized during parsing. The inherited sandbox path default still uses HOME. This method accepts text; callers own file IO.

YAML owns nonsecret settings. Secrets belong only in explicitly injected process
environment or referenced secret files/credential volumes. `database.env` is fixed
to `PG_RUNTIME_DSN`; its value must later pass the existing AppConfig DSN validator.
App credential `env` names reference environment variables containing key-file
paths, never inline keys. There is no implicit `.env` loading or arbitrary
environment override of YAML. Existing `from_env()` behavior remains unchanged.
A future consumer must reject conflicting sources and missing selected-mode
secret inputs before side effects; this foundation does not resolve those inputs.

CI requires version, system, database, CI settings and its read-only Controller
identity/App credential reference. It does not require Dispatch, agent definitions,
Worker credentials, trusted Git images or Docker. Supplied definitions are always
schema-checked for shape, unique IDs and conflicting identities/credential sources;
only the selected mode's references are resolved. Dispatch independently requires its own Controller reference and gate setting,
an explicit Worker identity, trusted Git image and a dev/code role linked to an
agent with its own credential reference. Identity IDs, installations, slugs, bot
IDs and credential references must be separate. Roles/providers outside that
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
review before any future use. A standalone `.runtime` YAML example is deferred
to 08C because the dedicated Coder publication helper prohibits `.runtime` paths.

```yaml
version: 1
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
credentials:
  - id: controller-key
    kind: github-app
    env: EXAMPLE_CONTROLLER_KEY_FILE
  - id: worker-key
    kind: github-app
    env: EXAMPLE_WORKER_KEY_FILE
  - id: agent-auth
    kind: agent-auth
    volume: agent-workflow-codex-auth-example
    purpose: codex-auth
agents:
  - id: coder
    runtime: codex
    provider: openai
    model: operator-selected-model
    effort: medium
    image: sha256:2222222222222222222222222222222222222222222222222222222222222222
    credential: agent-auth
roles:
  - id: dev
    phase: code
    agent: coder
dispatch:
  controller_identity: controller
  gate_required: true
  worker_identity: worker
  role: dev
  phase: code
  timeout_seconds: 1800
```

For a CI-only document, omit `trusted_git`, `agents`, `roles`, `dispatch`, the
Worker identity and both Worker/agent credential definitions. No environment
values are needed to validate either document. YAML's built-in booleans must be
used for bool fields; numeric IDs must be integers, not strings or booleans.

For Dispatch-only validation, omit `ci`; the explicit `dispatch` Controller
reference and gate setting apply. Missing or invalid references in the selected
section fail; unselected mode references are not resolved. Supplied sections
still undergo strict schema validation.
