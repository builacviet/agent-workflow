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

Use an existing **trusted local Linux Docker daemon**, including Docker Desktop
with WSL2 integration. Foreign containers, networks and volumes are allowed. The
runner creates a unique run scope and checks exact ownership before cleanup; it
does not inspect foreign resources beyond inventory names/IDs. No daemon is
installed, configured or destroyed. Production engine admission records the daemon
ID and subsequent operations check it. A manual `--daemon-id` is unnecessary.

After TL review, substitute the reviewed HEAD and an Owner-approved **PostgreSQL
16 registry digest** below. The PG digest is pulled and its immutable local ID is
recorded. Build/package downloads occur only in this authorized Owner run.

```sh
python scripts/run_worker_runtime_e2e.py \
  --expected-head TL_REVIEWED_HEAD \
  --docker-host unix:///var/run/docker.sock \
  --postgres-image postgres@sha256:OWNER_APPROVED_POSTGRES_16_DIGEST \
  --authorize-local-e2e
```

On WSL2, run from the Linux checkout with the existing Docker Desktop WSL
integration enabled, using its actual local Unix socket (usually the one above).
The Python environment must already contain the project dependencies. Do not run
this inside Commander or grant it Docker access. The authorization flag permits
only this fixture run; it grants no permission over other applications' resources.

The harness creates `agent-workflow-codex-auth-e2e-<run_id>`, an empty synthetic
volume carrying both its run label and `org.agent-workflow.credential=codex`.
Names must be absent before creation. Metadata and ownership are checked after
creation and immediately before Code. The real legacy OAuth volume and other
foreign volumes are never inspected, mounted, reused or deleted by this harness.

Production operators continue to provide the sole explicit `codex_auth_volume`
setting. Accepted names are exact legacy `techlead-review-poc_codex_auth`, or
`agent-workflow-codex-auth-` followed by 1–64 lowercase letters/digits/hyphens,
starting and ending with a letter/digit. A trusted administrator must provision
an existing local-driver volume with no driver options; namespaced volumes also
require `org.agent-workflow.credential=codex`. Legacy volumes retain compatibility
without that label. Credential provisioning/login is separate operator work;
this runner never performs it or migrates credentials. Production inspects only
configured volume metadata and fails closed before launch; it never implicitly
creates volumes. Only Code receives that mount.

Docker administrators are trusted. These checks do not protect against a hostile
concurrent Docker API writer replacing resources between observation and use.
Avoid concurrent management of this run's names, tags and dispatches. Container
collision checks precede launch; recovery checks confirmed immutable IDs, expected
image, private workspace, stage entrypoint/arguments and isolation. Unexpected
custom sandbox names are refused. Production stop semantics remain unchanged;
the fixture adds ownership guards before stop/reconcile.

## Acceptance map and limits

| AC | Runner evidence |
| --- | --- |
| AC1 | Clean exact committed source archive; distinct actual production image IDs; installed import closure, tooling/version, fixed entrypoint/user/workdir and invalid-stage checks in one conformance container per image |
| AC2 | Existing Controller dispatch/execution use cases, PG leadership/ledger/assignment/handoff and DockerRuntime; actual worker use cases with explicitly synthetic external ports in separate derived images |
| AC3 | Production immutable admission; independently inspected stage image, mounts, nonroot/read-only/capability policy, Test/Probe network none; typed correlation; disposable Git commit/handoff and joined PG state evidence |
| AC4 | Intended-stage failed Code/Test, timeout, stale/mismatched receipts; immutable replay-count snapshot; retained pin, refused replay and explicit reconciliation/ACKNOWLEDGED state |
| AC5 | Explicit local-E2E authorization and shared-daemon ownership checks; private run scope; acknowledged create IDs; uncertain-create/dependency retention; bounded operations and nonsecret atomic report; nonzero failure |
| AC6 | Offline regressions, Ruff/full suite and existing hosted CI; same Draft PR; independent TL review and Owner exact-HEAD execution remain required |

The launcher archives only committed ordinary files into a private
`/var/tmp/wfc-e2e-*` directory. It strips ambient credentials, PG/Git/proxy settings
and Docker contexts, creates an empty private writable HOME and DOCKER_CONFIG
inside that run directory for Docker CLI/Buildx state (never the operator's
credentials), then replaces itself with the archived host harness. One
atomic `report.json` holds both check results and the recovery journal; there is
no second report or parent supervisor to reconcile.

Actual production image checks and actual runtime-image Probe/Test/timeout checks
are separate from derived fixture execution. The latter copies only fixture
entrypoints, a Git bundle and an additional inherited seccomp restriction denying
`socket`/`socketpair`. Failure to install that restriction aborts. Production
Code/Prepare/Publish networking and security policy remain unchanged; fixture
network denial does **not** establish production network denial. PG uses a
run-owned non-internal bridge network, a dynamically allocated host port bound
only to 127.0.0.1, and tmpfs. Internal networks do not support this published
port on Docker Desktop. The bridge is not an egress isolation boundary.
The harness verifies the network and loopback binding before connecting and
records the current PostgreSQL setup step in the report. Workers receive no PG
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
Controller claims to 180 seconds for normal/fault-receipt scenarios and 60 seconds
for the deliberate timeout case, and total execution to a 3600-second host alarm. Cleanup
uses separately bounded commands after execution. Preserve the printed run
directory and `report.json`; it contains source/daemon/image identities, resource
create receipts, stage observations, case/PG conclusions and cleanup state, without
subprocess logs, environment values, PEM contents or fixture DB passwords.
A failed fixture subprocess records only a fixed diagnostic category and, when
available, its exit code, timeout, OS errno and Docker operation. Raw output
remains withheld; Docker Desktop build history may provide local build details.

Conformance/PG containers use separate create/start calls: immutable create IDs are
journalled before execution. **No confirmed ID means uncertainty**, even if a
current inventory is empty; the Docker create may settle later. Any unresolved
fixture/worker create, retained pin or unconfirmed runtime stop blocks deletion of
all dependent resources, including PG evidence. The report remains NOT VERIFIED
for cleanup/terminal state and the command returns nonzero. Acknowledged resources
are removed only after their identity/ownership match; cleanup stops at its first
failure and retains remaining dependencies. No prune, guessed cleanup or automatic
publication replay is permitted.

On failure, preserve the run resources and report; do not rerun the script or publication.
TL/Owner must reconcile the exact recorded resources and pending create outcomes
on the recorded daemon. Empty inventory alone is insufficient settlement evidence.
Mismatched/foreign resources stay untouched. Source, Git and fence files remain in
the private directory; downloaded/base images and build cache may remain too.
Cleanup PASS covers the recorded run resources and confirmed terminal state, not
an assertion that the engine's whole disk is empty.


### Recovery of a timed-out synthetic success publication

For the specific case of a fully observed, stopped Prepare/Code/Test/Publish
sequence with exit zero, a blocked first fixture dispatch, a confirmed local
Git commit and a retained engine pin, the Owner can use the reviewed runner
with `--recover-run /var/tmp/wfc-e2e-...`, `--expected-run-head OLD_SOURCE_SHA`
and `--published-head CONFIRMED_FULL_LOCAL_GIT_SHA`, along with the normal
exact current HEAD, approved PostgreSQL digest, socket and authorization flags.
This archives recovery code from the current reviewed HEAD, not from the old
mutable workspace. It validates the old journal, resource ownership, original
daemon, local receipt/Git parent and exact disposable PostgreSQL state.
Under Controller leadership it invokes existing guarded runtime reconciliation,
acknowledges the blocked dispatch and releases its pin before run-owned cleanup.
The original E2E remains FAIL; only recovery can become PASS. No publication,
dispatch, image build or live GitHub action is replayed. A recovery intent is
journalled before reconciliation; any partial or unsupported recovery stays
NOT VERIFIED and requires manual review, not another automatic attempt.
