# Owner-local worker runtime verification

Status: **OWNER_LOCAL_E2E_PENDING**. Coder does not build/run Docker in Commander.
TL must review the exact committed HEAD before Owner executes it.

## Skeleton and acceptance map

| AC | Implementation boundary | Evidence |
| --- | --- | --- |
| AC1 | Runner archives clean HEAD; actual production Dockerfiles build separately | Source SHA, daemon identity, immutable IDs, installed-content and fixed-entrypoint checks |
| AC2 | Test-only derived entrypoints inject local Git/publication and deterministic executor ports | Production Controller dispatch and execution service, PostgreSQL adapters, DockerRuntime and worker use cases |
| AC3 | Production admission, workspace/result codec and stage security remain active | Image pins, typed correlation, mount/network inspection, Git commit/handoff and PostgreSQL state |
| AC4 | Fixture cases select success, failed code/test, timeout and mismatched receipt | Expected failures, retained engine evidence, explicit reconciliation, no publication replay |
| AC5 | Explicit empty disposable engine, private run directory, exact ownership journal | Bounded commands, nonsecret report, exact cleanup or retained recovery evidence, nonzero failures |
| AC6 | Offline focused tests, Ruff, full pytest and existing hosted CI | Draft PR exact-HEAD handoff; Docker acceptance remains Owner-local pending |

Production image conformance, derived fixture execution and live external behavior
are separate evidence. Synthetic GitHub-shaped URLs are inert receipt data. No
fixture verifies GitHub or a model provider. Fixtures never ship in production
images. The legacy smoke script remains until its probe/test/timeout coverage is
actually verified by the replacement.

## Prerequisites and one command

Use a trusted Linux/WSL2 checkout with Python 3.11+, Git, Docker CLI and the
project's existing `test,mcp,postgres` dependencies installed in its selected
Python environment. No dependency installation is performed by this runner.
Use an **exclusively owned disposable local Linux daemon**, a dedicated socket
other than `/var/run/docker.sock` or `/run/docker.sock`, and an Owner-verified daemon
ID. A different socket name alone does not prove isolation. The daemon must
support the production seccomp, memory, CPU, PID and swap-limit admission checks.
Fixture network restrictions support Linux x86_64 and aarch64 only.

Before invocation, Owner supplies the exact TL-reviewed 40-character HEAD, the
verified daemon ID and an approved PostgreSQL **16** registry digest. PostgreSQL
uses the image's normal entrypoint and data layout; unrelated PG versions are not
supported. The digest is pulled and its local immutable image ID is recorded.
No daemon is created or reconfigured by the runner. Build/package downloads are
permitted during the authorized builds only. This is not a production deployment.

From the clean checkout at the reviewed HEAD, run this single command, replacing
the four uppercase values with the reviewed source and isolated-engine values:

```sh
python scripts/run_worker_runtime_e2e.py \
  --expected-head TL_REVIEWED_HEAD \
  --docker-host unix:///PATH_TO_DISPOSABLE_ENGINE/docker.sock \
  --daemon-id OWNER_VERIFIED_DISPOSABLE_DAEMON_ID \
  --postgres-image postgres@sha256:OWNER_APPROVED_POSTGRES_16_DIGEST \
  --authorize-disposable-engine
```

Do not run this in Commander. Do not substitute a shared Docker engine or escalate
privileges to make a failing preflight pass. All containers (including stopped
ones), volumes and nondefault networks must be absent initially. The preflight
lists volume **names only**; any existing legacy OAuth volume causes refusal
without inspecting its contents. A fresh, run-labelled **empty synthetic** volume
is created only on the explicitly authorized engine. No real OAuth data is read,
reused or deleted. Use one writer for that disposable daemon for the whole run.

## What runs and what it proves

The runner refuses dirty tracked/untracked source and a different reviewed HEAD.
It archives committed files into a private `/var/tmp/wfc-e2e-*` directory and runs
the archived harness with credential, Git configuration, proxy and database
environment variables removed. Docker contexts cannot override the explicitly
selected socket. The daemon ID is checked before fixture operations and production
DockerRuntime retains its own daemon/image admission and recovery checks.

Both actual production Dockerfiles build from that archived source. The report
records their distinct immutable IDs, installed import closure, absence of the
other worker/Controller/database code, fixed entrypoints and nonroot identity.
It verifies the installed Codex version without a model call, fail-closed invalid
stage entrypoints and the actual runtime image's Probe/Test/timeout behavior through
production DockerRuntime. Probe checks the retained sandbox write boundary.

Separate derived images copy only fixture entrypoints, a synthetic Git bundle and
a fixture-only seccomp restriction. They retain the production installed modules,
nonroot user and immutable-image admission. No fixture is copied by a production
Dockerfile. The test-only entrypoints install an additional, inherited Linux
seccomp filter denying `socket` and `socketpair` before executing any fixture use
case; failure to install it aborts the fixture. This prevents network calls even
though production Code/Prepare/Publish launch network settings remain unchanged.
It does **not** prove production Code/Prepare/Publish are network-disabled.
Test/Probe continue to require Docker `network=none`. PostgreSQL runs on a separate
run-owned internal network with only a loopback ephemeral port and tmpfs data.
No Worker receives PostgreSQL credentials, the host socket or host environment.

Production `RunDispatchPassUseCase`, `AgentExecutionService`, PostgreSQL leadership,
ledger, assignment reader, task authorization and handoff use case coordinate the
fixture. Production DockerRuntime runs Prepare → Code → Test → Publish; the harness
observes the launched immutable image, mounts, nonroot/read-only/capability policy
and Test/Probe networking before production phase cleanup. Trusted stages receive
only a synthetic non-key PEM; Code receives only the empty synthetic OAuth volume.
The real trusted worker use cases receive local filesystem/Git and fake publication
ports. The real ExecuteAgent use case receives a deterministic executor. The fixture
version declaration supports the existing codec; it is not Codex inference evidence.
A GitHub-shaped receipt URL is inert data and is never dereferenced.

The fixture produces a deterministic commit and handoff in a disposable bare Git
remote, then checks the matching HEAD, task state and PostgreSQL evidence. The local
Controller deliberately has CI tracking disabled by explicit constructor policy;
it does not contact GitHub or verify real CI. Hosted CI on this implementation's
Draft PR is separate evidence. Runtime/provider/model/effort telemetry and live
GitHub publication remain **NOT VERIFIED**.

Fault cases require failure at the intended stage: failed Code, failed Test,
Code timeout, stale input SHA and mismatched dispatch receipt. They require a
BLOCKED ledger row, retained engine pin, no Publish/handoff/runtime evidence, a
refused second Controller pass, then explicit local reconciliation and
ACKNOWLEDGED terminal state. Publication is never automatically replayed. This is
not a Controller crash/host reboot or uncertain remote publication acceptance test.

## Reports, cleanup and recovery

The command prints the private run directory. Preserve its `report.json` and
`journal.json` as exact-HEAD Owner evidence. Reports contain PASS/FAIL/NOT VERIFIED,
source/daemon/image identities, stage mount destinations, exit states, case/ledger
conclusions and cleanup outcome. They withhold subprocess logs, environment values,
PEM contents and fixture database credentials. A failure returns nonzero; expected
faults pass only when the expected stage and recovery assertions succeed.

Fixture commands have bounded timeouts: image builds 900 seconds each, image pull
300 seconds, ordinary commands 30 seconds, each Controller claim 60 seconds, outer
runner 3600 seconds. Cleanup has separately bounded commands; the outer bound may
interrupt cleanup. This is why the ownership journal is written **before** effects.

Cleanup removes only exact recorded resources whose current IDs and ownership
labels match this run. Production phase cleanup uses the exact dispatch identities
and persisted daemon pin. No broad prune, guessed prefix deletion or foreign
resource removal is allowed. Synthetic source, Git, reports and fence evidence stay
in the private run directory. Base/downloaded images and builder cache may remain;
cleanup PASS means the journalled run resources and dispatched containers are gone,
not that the entire daemon disk is empty.

On interruption or uncertain creation/cleanup, retain the directory and isolated
engine. Do not rerun publication or relaunch the script on that engine. Inspect the
recorded daemon ID, exact resource IDs/labels, dispatch names, ledger conclusions
and fence files. A mismatched resource must remain untouched. Route unresolved
recovery to TL/Owner; do not repair operator configuration or delete credential
volumes. Owner may dispose of their dedicated engine after preserving evidence;
this runner never destroys an engine or performs broad cleanup.

Success is **derived fixture E2E plus production image conformance**, not full
product/live-service acceptance. Coder hands off as `OWNER_LOCAL_E2E_PENDING` after
existing hosted CI. TL reviews exact HEAD before Owner runs this command, and only
Owner can merge after reviewing the exact-HEAD local evidence.
