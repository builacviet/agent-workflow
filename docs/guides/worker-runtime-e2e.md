# Owner-local worker runtime verification

**OWNER_LOCAL_E2E_PENDING.** TL must review exact HEAD before Owner runs this
command. Coder does not build/run Docker in Commander. Owner alone merges after
reviewing exact-HEAD local evidence. No dependency or daemon installation is part
of this runner.

## Prerequisites and one command

Use trusted Linux/WSL2, Python 3.11+, Git, Docker CLI and the project's existing
`test,mcp,postgres` dependencies. The Controller remains a Python process on the
host. Fixture socket restrictions support Linux x86_64 and aarch64 only. Docker
must enforce the production seccomp, CPU, memory, PID and swap-limit checks.

Owner must dedicate an **exclusively owned, empty, disposable engine** to this run.
An existing Docker Desktop/WSL2 engine and its usual local socket are permitted
under that condition; a different socket name does not establish isolation.
Existing containers (including stopped ones), volumes or nondefault networks cause
refusal. No engine is installed, configured or destroyed. The runner discovers and
records the selected daemon ID through production admission, then pins/checks it
for subsequent operations. A manual `--daemon-id` argument is no longer needed.

After TL review, substitute the reviewed HEAD and an Owner-approved **PostgreSQL
16 registry digest** below. The PG digest is pulled and its immutable local ID is
recorded. Build/package downloads occur only in this authorized Owner run.

```sh
python scripts/run_worker_runtime_e2e.py \
  --expected-head TL_REVIEWED_HEAD \
  --docker-host unix:///var/run/docker.sock \
  --postgres-image postgres@sha256:OWNER_APPROVED_POSTGRES_16_DIGEST \
  --authorize-disposable-engine
```

Select the existing engine's actual local Unix socket if it differs. Do not run
this in Commander, on a shared engine, or escalate privileges to pass preflight.
Use one writer for the engine throughout the run.

The hardcoded production Code credential-volume name,
`techlead-review-poc_codex_auth`, still requires isolation. Preflight lists volume
**names only** and refuses an existing volume without inspecting its contents.
Only a new run-owned, labelled, **empty synthetic** volume is created. A real OAuth
volume is never read, reused or deleted. If the ordinary Desktop engine contains
that volume or other work, this command cannot safely run there in current scope.

A separate production amendment would be needed to support coexistence with the
real legacy OAuth volume: inject an explicitly approved, validated Code credential
volume reference instead of enforcing the fixed name in
`DockerRuntime._docker_bound` and `worker_config.validate_config`, with matching
admission/ownership regressions. That change is **proposed only**, requires separate
TL/Owner approval, and is not implemented here. No production test bypass is used.

## Acceptance map and limits

| AC | Runner evidence |
| --- | --- |
| AC1 | Clean exact committed source archive; distinct actual production image IDs; installed import closure, tooling/version, fixed entrypoint/user/workdir and invalid-stage checks in one conformance container per image |
| AC2 | Existing Controller dispatch/execution use cases, PG leadership/ledger/assignment/handoff and DockerRuntime; actual worker use cases with explicitly synthetic external ports in separate derived images |
| AC3 | Production immutable admission; independently inspected stage image, mounts, nonroot/read-only/capability policy, Test/Probe network none; typed correlation; disposable Git commit/handoff and joined PG state evidence |
| AC4 | Intended-stage failed Code/Test, timeout, stale/mismatched receipts; immutable replay-count snapshot; retained pin, refused replay and explicit reconciliation/ACKNOWLEDGED state |
| AC5 | Explicit exclusive-engine authorization; private run scope; acknowledged create IDs; uncertain-create/dependency retention; bounded operations and nonsecret atomic report; nonzero failure |
| AC6 | Offline regressions, Ruff/full suite and existing hosted CI; same Draft PR; independent TL review and Owner exact-HEAD execution remain required |

The launcher archives only committed ordinary files into a private
`/var/tmp/wfc-e2e-*` directory. It strips ambient credentials, PG/Git/proxy settings
and Docker contexts, then replaces itself with the archived host harness. One
atomic `report.json` holds both check results and the recovery journal; there is
no second report or parent supervisor to reconcile.

Actual production image checks and actual runtime-image Probe/Test/timeout checks
are separate from derived fixture execution. The latter copies only fixture
entrypoints, a Git bundle and an additional inherited seccomp restriction denying
`socket`/`socketpair`. Failure to install that restriction aborts. Production
Code/Prepare/Publish networking and security policy remain unchanged; fixture
network denial does **not** establish production network denial. PG uses a private
internal network, loopback ephemeral port and tmpfs. Workers receive no PG
credentials, host environment or Docker socket.

Trusted fixture ports use local Git, synthetic identity and fake publication;
ExecuteAgent receives a deterministic executor. GitHub-shaped receipt URLs are
inert and never dereferenced. The fixture version supports the existing codec and
is not Codex inference evidence. Controller CI tracking is explicitly disabled
for the fixture. Live GitHub/model/effort behavior, Controller crash/reboot recovery,
uncertain remote publication and full product acceptance remain **NOT VERIFIED**.
Production Dockerfiles never copy these test fixtures. The legacy smoke script is
retained until actual replacement Probe/Test/timeout evidence is reviewed.

## Timeout, cleanup and recovery evidence

The production timeout test writes a unique marker from inside the sleeping pytest
workload. PASS requires a confirmed container ID/start, that exact marker, no
startup/OOM failure, a spent runtime budget and a still-running workload or worker
exit 124. Immediate/prelaunch exceptions and unrelated exits fail. Production stop
must confirm absence and finish in less than 15 seconds; failures retain the pin.

Builds are bounded to 900 seconds each, pulls to 300, ordinary commands to 30,
Controller claims to 60 and total execution to a 3600-second host alarm. Cleanup
uses separately bounded commands after execution. Preserve the printed run
directory and `report.json`; it contains source/daemon/image identities, resource
create receipts, stage observations, case/PG conclusions and cleanup state, without
subprocess logs, environment values, PEM contents or fixture DB passwords.

Conformance/PG containers use separate create/start calls: immutable create IDs are
journalled before execution. **No confirmed ID means uncertainty**, even if a
current inventory is empty; the Docker create may settle later. Any unresolved
fixture/worker create, retained pin or unconfirmed runtime stop blocks deletion of
all dependent resources, including PG evidence. The report remains NOT VERIFIED
for cleanup/terminal state and the command returns nonzero. Acknowledged resources
are removed only after their identity/ownership match; cleanup stops at its first
failure and retains remaining dependencies. No prune, guessed cleanup or automatic
publication replay is permitted.

On failure, preserve the engine and report; do not rerun the script or publication.
TL/Owner must reconcile the exact recorded resources and pending create outcomes
on the recorded daemon. Empty inventory alone is insufficient settlement evidence.
Mismatched/foreign resources stay untouched. Source, Git and fence files remain in
the private directory; downloaded/base images and build cache may remain too.
Cleanup PASS covers the recorded run resources and confirmed terminal state, not
an assertion that the engine's whole disk is empty.
