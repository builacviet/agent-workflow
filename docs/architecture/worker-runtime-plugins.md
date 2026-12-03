# Worker Runtime Adapter â€” CURRENT and TARGET contract

## Current dispatch path

CLI Presentation invokes `RunDispatchPassUseCase`. Dispatch Composition preflights
the local settings, constructs one approved registry per scope, and injects
`AgentExecutionService` directly. Dispatch checks Domain eligibility, exact task
identity and the allowlist before the Service is called. The per-claim factory
creates a `SandboxManager`, the Docker adapter and the workspace adapter only
after the claim and leadership checks. The sandbox uses the state directory from
the entrypoint's validated `AppConfig`.

The Application Service builds the typed request, obtains the runtime plan and
coordinates Prepare → Code → Test → Publish. It records runtime evidence, submits
the handoff and tracks CI for the exact published HEAD. Dispatch commits finish,
clears the terminal engine pin through the same adapter, then releases leadership.
A phase or publication failure can leave the pin and ledger available for
reconciliation.

The Application runtime DTOs and `IAgentRuntimePlugin` contract remain unchanged.
`RuntimeRegistry` validates role, phase, capabilities, plan and image approval.
Dispatch supports Dev Code with the built-in Codex CLI plugin and its existing
device-login profile. Docker stage execution and engine recovery live in
`infrastructure/runtime/docker_runtime.py`. Snapshot and result checks live in
`workspace.py`, local preflight in `worker_config.py`, and the outbound Worker
assignment payload in `worker_payload.py`. The trusted Git worker owns Prepare
and Publish credentials. The sandbox transport and detached watchdog remain in
`sandbox.py` and `sandbox_watchdog.py`.

## Independent worker images

Phase 3.1 is retired. The Controller YAML/AppConfig cutover is merged (#210); use the [Controller configuration guide](../guides/controller-configuration.md) and tracked [YAML example](../../.runtime/agent-workflow.yaml.example). Legacy Controller JSON configuration and its two templates are retired; Worker request/result JSON and task-specification contracts remain unchanged. CI-only modes resolve their own settings and do not require Worker credentials, runtime images or Docker. Dispatch resolves the selected dev/code role and agent into typed `WorkerSettings`, with separate Controller/Worker identities, explicit credential references and immutable image pins. Other declared roles/providers and instruction references are inert; no new role routing or instruction execution is implied. This is the current source contract, not a live deployment runbook. Immutable image manifest generation and automatic registration remain separate target work (RUNTIME-02).

Build commands for a disposable, separately authorized development environment (see the Owner-local G3D harness below for verification requirements):

```sh
docker build -f docker/trusted-git.Dockerfile -t agent-workflow-trusted-git:local .
docker build -f docker/agent-runtime.Dockerfile -t agent-workflow-agent-runtime:local .
docker image inspect --format '{{.Id}}' agent-workflow-trusted-git:local
docker image inspect --format '{{.Id}}' agent-workflow-agent-runtime:local
```

Build `docker/trusted-git.Dockerfile` and `docker/agent-runtime.Dockerfile`
independently. The former removes base Node/Yarn tooling and contains only the
Trusted Git worker plus its shared leaf dependencies; the latter contains the
Agent Runtime worker, wire codec and application errors. Neither copies the
Controller, persistence adapters or the other worker. The runtime retains the
existing Codex 0.161.0 and dev test tooling. COPY/import closure is checked offline;
actual image builds and two-worker execution require Owner-local G3D evidence.

In canonical YAML, set `trusted_git.image` and the selected `agents[].image` to distinct operator-approved local `sha256:` IDs (64 lowercase hex characters). Replace the tracked example's placeholders with independently inspected IDs. `AppConfig` resolves them into `WorkerSettings.trusted_git_image_id` and `WorkerSettings.agent_runtime_image_id`. The old flat Controller JSON configuration is rejected; no mutable-tag discovery or fallback is available.
Composition injects the runtime pin into the single built-in plugin registration.
Prepare/Publish use the trusted pin; built-in Code and all Test/Probe stages use
the runtime pin. Custom Code retains its own registry pin, `runtime_image`
reference and generic sandbox restrictions; its Test/Probe still use the fixed
built-in runtime entrypoint.

Before mounting credentials, the bound daemon must identify a local Linux image
matching the selected pin, without declared volumes or unapproved environment.
The built-in-only image environment allowance includes nonsecret Node/Yarn version
metadata and `CODEX_HOME`; generic custom-image admission stays unchanged.
Launch uses the immutable ID with `--pull=never`; independent host inspection of
the exact named container must match before its output is accepted. Model/effort
telemetry remains UNVERIFIED. Entrypoints accept only fixed stage names; the generic
unconfigured worker main remains fail closed.

Prepare/Publish alone mount the scoped GitHub PEM read-only. Code alone mounts the
dedicated OAuth volume. Code/Probe retain the seccomp profile; Test/Probe have no
auth mount and use network none. This separates images and credentials by stage;
it does not establish strict isolation between code executions sharing that OAuth
volume. Worker-local subprocess bounds and typed code deadlines retain the G3B
behavior, including deadlines beyond 1800 seconds. Engine/name/fencing and cleanup
records retain their existing recovery semantics.

The legacy runners package and root compatibility import have been removed.
Live Docker conformance remains unverified.

**NOT CURRENT:** generic Planner/QC/Reviewer adapter role routing, a public plugin installation/SDK marketplace, a Docker/Podman interchangeable ExecutionBackend port, trusted model/effort attestation or automatic provider credentials. Do not report these as implemented.

## TARGET (proposed)

- WorkerRuntimePort: versioned request/manifest/capabilities, bounded plan, untrusted result, explicit error/cancellation contract. Application has no Codex/Claude/Gemini provider branches.
- WorkerRuntimeRegistry: approved adapters only; capability/role/phase negotiation; rejects unsupported versions, models, image IDs, paths, environment and credentials. No arbitrary dynamic plugin loading from untrusted workspace.
- ExecutionBackendPort: start/observe/timeout/stop/reconcile isolated attempts, with engine identity and independently verified immutable image. Docker adapter first, Podman only after separately approved tests.
- Runtime metadata and model/effort telemetry are **claims unless the host independently verifies them**; a plugin cannot self-certify the execution environment.
- Prepare/Publish retain independent trusted GitHub App permissions. Code/Test receive no workflow database, repository credentials, secrets or Docker socket.
- Adapter failure, network ambiguity, Controller death and publication uncertainty must fail closed. Distinct dispatch/attempt identifiers and durable recovery evidence are required.

## Compatibility and acceptance

An additional approved coding runtime should require **only** a version-compatible adapter, approved manifest/image/configuration and contract tests. Domain/Application business decisions and Controller orchestration do not gain provider-specific conditionals.

For any new adapter test: unsupported runtime/version/capability/role/phase, wrong image, malicious output, secret env value, timeout, cancellation, execution recovery, independent evidence and unchanged Code/Test isolation. Role expansion and new execution backend remain separate approved tasks; neither is required by R0.

## G3D Owner-local verification harness

The [local E2E guide](../guides/worker-runtime-e2e.md) documents the opt-in runner
and separates actual production-image conformance, derived fixture execution and
unverified live services. `scripts/run_worker_runtime_e2e.py` requires a clean
TL-reviewed HEAD and `--authorize-local-e2e` on a trusted local Linux daemon,
including an occupied Docker Desktop/WSL2 engine. Foreign resources are allowed;
only exact run-owned resources can be removed. It never reads operator credentials
or inspects/reuses the legacy OAuth volume. Test-only
entrypoints inject local Git/publication and deterministic executor ports while
retaining the production worker use cases, Controller dispatch, PostgreSQL ledger,
DockerRuntime admission and typed contracts. Additional fixture-only seccomp denies
socket creation; production launch networking and security policy are unchanged.

The existing smoke script remains pending actual Owner-local Probe/Test/timeout
evidence. Coder offline tests and hosted CI do not establish Docker acceptance:
**OWNER_LOCAL_E2E_PENDING** until Owner records evidence for the exact reviewed HEAD.

The correction round records all results and recovery intent in one atomic report.
Unacknowledged creates cannot be settled by an empty inventory; pending work or
engine pins preserve dependent resources and cause nonzero exit. The production
timeout requires proof of the intended sleeping workload, a spent budget and
bounded confirmed stop. The approved shared-engine amendment validates the sole resolved
`WorkerSettings.codex_auth_volume` in runtime admission. Current YAML references
an agent credential with `kind: agent-auth`, `purpose: codex-auth` and a
`volume` named `agent-workflow-codex-auth-<safe suffix>`; `AppConfig` resolves
the selected agent's reference into that setting. The lower-level runtime
validator retains exact legacy-name compatibility, but the current YAML schema
does not accept the legacy volume name. Namespaced volumes require the actual
Docker label `org.agent-workflow.credential=codex`, local driver and no driver
options.
Production inspects exact existing metadata only and never provisions volumes.
The harness creates a unique synthetic labelled volume, verifies ownership before
Code, and guards dispatch launch/stop/reconcile by recorded immutable IDs, image,
private workspace and stage metadata. Uncertain observations preserve dependencies.
Trusted Docker administrators remain the boundary; hostile concurrent API writers
are outside this guarantee. See the guide for WSL2 usage and separate trusted
operator credential provisioning.
