# SH-CFG-4 â€” Local implementation handoff

## Delivery and authorization

- Task: SH-CFG-4, normalized runtime model catalog, dynamic admission, and Admin UI.
- Direct Owner dispatch: approved pasted task contract. After local implementation, Owner explicitly authorized commit, push, and one Draft PR on `task/SH-CFG-4` using Git/GitHub API directly with the verified Coder App because the installed publication helper accepts only `codex/*` branches.
- Worktree: `D:\WORK\Project\agent-workflow\.worktrees\sh-cfg-4`.
- Branch: `task/SH-CFG-4`.
- Approved implementation base: `bf0f9d18b1cc1b0d9eeb7867560d15c4abdfc0bd`. The Draft PR records the exact published implementation HEAD and CI evidence.
- Delivery includes the implementation, new migration, and this handoff on the ordinary task branch. Publication uses `builacviet-wfc-coder[bot]` (bot ID 352479980), with no Owner credential substitution. Owner alone reviews the merge decision; no self-approval, force-push, or merge is authorized.
- Primary checkout and its existing local changes were left untouched.

## Implementation

The new `runtime_models` catalog stores enabled models, provider, quota bucket, and supported efforts. Empty agent model restrictions inherit enabled entries for that runtime/provider; explicit restrictions intersect the catalog. Routing and task assignment validation enforce catalog admission, efforts, and routing quota consistency.

Dispatch obtains a fresh catalog-backed plugin registry on admission. New enabled models can be admitted without editing plugin constants; disabled models and unsupported efforts are rejected. Built-in offline defaults remain available when no catalog is supplied explicitly, while a live empty database catalog fails closed. Agent overrides also allow an explicitly selected enabled model when their previous default has been retired.

The authenticated Admin API adds GET/PUT/DELETE `/api/runtime-models`. New mutations use scoped Application use cases constructed by Composition and invoked by the Interface. The Agents & Routing UI provides a catalog table with creation, editing, enable/disable, and deletion, plus blank agent restrictions for inheritance. `role_routing` and the YAML schema remain unchanged.

## AC-to-evidence map

| AC | Implementation and local evidence | Result / limits |
| --- | --- | --- |
| 1 | `alembic/versions/pg02q_runtime_models_catalog.py`; `RuntimeModelRow` in `models.py`; `session_factory.EXPECTED_REVISION`; updated `test_pg_connection.py`. `test_runtime_models_migration_seed_and_downgrade_on_disposable_sqlite` checks revision linkage, 16 seeds, groups/providers/buckets/efforts, composite PK, constraints, and downgrade. `test_runtime_model_nonempty_constraints_reject_blank_values` checks all five nonempty constraints. | PASS for local adapter/schema tests. PostgreSQL 16 migration execution NOT VERIFIED. |
| 2 | Domain `RuntimeModelConfig` and validator; Application DTOs/ports/snapshot/use cases; PostgreSQL reader/repository. Tests cover immutable effort tuples, invalid slugs/efforts/boolean, CRUD, snapshot reads, corrupt persisted data, and rejecting invalid commands before repository/UoW calls. | PASS in local tests. |
| 3 | `effective_agent_models`, phase snapshot/validation, task create/update helpers, dynamic config overlay, dispatch registry composition, and registry refresh provider. Runtime tests cover inheritance, explicit restrictions, disabled/wrong-runtime/wrong-provider models, quota/effort admission, a new model absent from constants, reload after changes, and retired defaults. Worker image tests cover the three new Codex offline fallback models. | PASS in local behavioral tests; live Controller/worker execution NOT VERIFIED. |
| 4 | Web API schemas/routes and scoped use-case factories; shared frontend API types/client; `AgentsRoutingView.tsx` catalog editor and inheritance hints. API tests cover CRUD, body/query deletion, missing entries, authorization, invalid payloads without mutation, and omitted agent restrictions. TypeScript/build validation recorded below. | PASS for API tests and frontend compilation/build. Interactive browser verification NOT VERIFIED. |
| 5 | This handoff records scope, verification, limitations, and post-merge commands. | Local handoff provided. Commit/push/Draft PR authorized by subsequent Owner instruction; consult the PR for current SHA-bound CI evidence. |

## Verification environment

- Windows; Python 3.12 at `C:\Users\mrviet\AppData\Local\Programs\Python\Python312\python.exe`.
- Python imports resolved from this worktree using `PYTHONPATH=src`.
- Frontend dependencies installed into this worktree using `npm ci --offline --no-audit --no-fund` (exit 0, 136 packages; npm reported its existing esbuild install-script approval notice).
- All tests used disposable in-memory SQLite or test filesystem state. No shared database, Docker deployment, or production migration was performed. Local test results predate publication; subsequent publication is separately authorized above.
- Pytest temporary roots were explicitly placed under `C:\Users\mrviet\Documents\ChatGPT\Agent Workflow Hub 2\.tmp` because the default Windows pytest temp directory was inaccessible. Earlier failed attempts were preserved.

## Verification results

**Required suite: exit 1; 349 passed, 3 failed, 0 skipped, one existing Starlette/httpx warning in 169.02s.** All three failures are the baseline Windows subprocess smoke-test issue described below. The final API/Composition wiring was subsequently checked by the 135-test API/architecture rerun; other code did not change after the required suite started. JUnit evidence: `C:\Users\mrviet\Documents\ChatGPT\Agent Workflow Hub 2\.tmp\sh-cfg-4-final-7.xml`.

Required suite command (with a dedicated `--basetemp` and JUnit output outside the repository):

```powershell
$env:PYTHONPATH = 'src'
python -m pytest tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/runtime/test_dynamic_dispatch_resolution.py tests/unit/infrastructure/test_worker_images.py tests/unit/interfaces/web_api/test_web_api.py tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py tests/policy/test_architecture_boundary.py tests/policy/test_architecture_policy.py -q --tb=short --basetemp='C:/Users/mrviet/Documents/ChatGPT/Agent Workflow Hub 2/.tmp/sh-cfg-4-final-7' --junitxml='C:/Users/mrviet/Documents/ChatGPT/Agent Workflow Hub 2/.tmp/sh-cfg-4-final-7.xml'
```

| Check | Observed result |
| --- | --- |
| `python -m ruff check` on all 24 changed/new Python files | PASS, exit 0. |
| `python -m ruff format --check` on the same files | PASS, exit 0; 24 files formatted. |
| API and architecture policy rerun after the final scoped-use-case wiring change: `python -m pytest tests/unit/interfaces/web_api/test_web_api.py tests/policy/test_architecture_policy.py -q --tb=short --basetemp=.../sh-cfg-4-api-final-9` | PASS, exit 0; 135 passed, one existing Starlette/httpx deprecation warning. |
| Additional compatibility check: `python -m pytest tests/integration/postgres/test_pg_connection.py tests/unit/infrastructure/test_agy_plugin.py tests/unit/infrastructure/test_gemini_plugin.py -q --tb=short --basetemp=.../sh-cfg-4-compat-8` | PASS, exit 0; 53 passed, 1 skipped. The skipped test requires live PostgreSQL. |
| `npx tsc --noEmit` in `frontend` | PASS, exit 0. |
| `npm run build` in `frontend` | PASS, exit 0; Vite produced the production bundle. |
| `git diff --check`; exact changed-path comparison against the task allowlist | PASS for the original 28 paths; Owner subsequently approved the two PostgreSQL test paths listed in the CI follow-up below. No policy tests or instructions were modified. |
| `python -m agent_workflow.interfaces.cli.verify_fast --root . --tests <six affected unit test files> --no-autofix` | Exit 1 at scope validation: `protected_paths_touched: alembic/versions/pg02q_runtime_models_catalog.py`. The CLI has no option to carry the task's existing HIGH migration approval. No gate was changed or suppressed; the task-approved direct pytest/Ruff commands above were executed instead. |
| Live PG16 migration/adapter checks, deployed Controller/worker execution, interactive UI | NOT VERIFIED locally. |
| GitHub PR/CI | Tracked in the Draft PR description for its exact implementation HEAD. No CI result is claimed in this pre-publication file. |

### Existing Windows smoke-test failures

The three parameterizations of `test_worker_entrypoint_executes_scoped_smoke_target` fail in the unchanged worker smoke-test subprocess setup. That test deliberately constructs an environment containing only `PATH` and `PYTHONPATH`, omitting Windows `SystemRoot`. The auto-loaded anyio pytest plugin imports `_overlapped`, which raises `OSError: [WinError 10106]`.

The exact smoke-test functions loaded from approved baseline `bf0f9d1` were executed against unchanged worker Docker COPY closures: all three reproduced the same failure. An independent repository-free subprocess `python -c "import _overlapped"` likewise failed with the stripped environment (exit 1), and passed when `SystemRoot` was provided (exit 0). This task does not alter that unrelated subprocess environment or suppress the tests/plugins. Hosted Linux CI remains outstanding.

## Checked self-review

- [x] AC / regression / compatibility: inspected; catalog behavior and legacy explicit restrictions have local regression coverage. Verification limits are recorded above.
- [x] Scope / HIGH authorization: original paths are authorized by the direct task; migration/revision/API admission approvals were supplied. Subsequent Owner scope amendments for test updates are listed below.
- [x] Architecture / PostgreSQL: immutable typed values, pure Domain validation, parameterized persistence, and caller-owned UoW writes. New Composition providers yield scoped use cases; Interfaces invoke them. No transaction/isolation/lifecycle changes.
- [x] Validation / security: invalid direct commands do not enter a write scope; invalid stored catalog values fail closed; existing Admin authentication protects all new endpoints; runtime manifests remain bounded by plugin provider/effort capabilities and catalog enablement.
- [x] External effects: local verification plus explicitly authorized task-branch publication through the verified Coder App. No merge, live DB migration, or deployment.
- [x] Tests / CI: local evidence and baseline Windows failures separated; no CI readiness claim.

## Owner follow-up

1. Independently review the Draft PR on `task/SH-CFG-4` and its required GitHub CI for the exact published HEAD. Owner alone decides whether to merge.
2. After merge, apply `alembic upgrade head` using the authorized migrator configuration, then run `.\scripts\deploy-local.ps1 -Pull`.
3. Verify catalog CRUD and model admission against PostgreSQL 16 and the deployed Controller. Retain `role_routing` and the current YAML schema until SH-CFG-5.

Status: **IMPLEMENTED / DRAFT_PUBLICATION_REQUESTED**; the Draft PR description records the observed publication and CI state. Local Windows smoke-test limitations and live PG16 verification are distinguished above.


## CI follow-up on Draft PR #380

- Initial published implementation HEAD: `25a5b59fec2aab75d835eb2a5ef850f9c7c5d530`; synthetic PR merge SHA `8b26289d7bfd32715601f163b62228cb9d04ad9a`.
- Initial CI: [run 52933520818](https://github.com/builacviet/agent-workflow/actions/runs/52933520818), `pull_request`. Frontend and Compose smoke passed. PostgreSQL integration reported 5 failed / 335 passed / 1 skipped. Full pytest reported 17 failed / 3162 passed / 183 skipped, with 39 subtests passed.
- Owner explicitly approved adding `tests/integration/postgres/test_pg_migrations.py` and `tests/integration/postgres/test_dynamic_config_live.py` to the write scope and pushing corrections into the same Draft PR.
- Updated schema/current-head expectations and the legacy Agy fixture to the seeded canonical model. Added PG16 catalog seed/constraint/downgrade and CRUD/inherited-admission coverage; retained negative validation and isolated-test cleanup.
- Corrected dispatch composition to retain the identical registry object across local-only preflight and execution, with lazy catalog reads after opening the factory. A focused regression checks shared identity and rejects stale offline defaults after catalog activation. No admission rule or lifecycle assertion was relaxed.
- Local follow-up: PostgreSQL migration/dynamic-config files: **7 passed, 15 skipped**, exit 0 (no disposable PG_TEST_DSN locally). Dynamic config, dispatch resolution, and notification composition tests: **91 passed**, exit 0. Changed Python Ruff check/format verification is recorded before the follow-up commit.
- Remaining full-suite fixture updates were identified in `tests/unit/infrastructure/database/test_postgres_import_compatibility.py` (new canonical ORM mapping) and `tests/e2e/test_pg_controller_once_e2e.py` (mock the new catalog read while retaining forbidden external-effect checks). Owner subsequently approved both additional test paths before they were edited.
- Follow-up publication and rerun results are maintained in PR #380's description for its current exact HEAD. Initial-SHA CI is historical evidence only.


### Final offline-fixture scope amendment

- Owner explicitly authorized `tests/unit/infrastructure/database/test_postgres_import_compatibility.py` and `tests/e2e/test_pg_controller_once_e2e.py`, including follow-up commit/push on the same Draft PR #380.
- The canonical ORM test now includes `RuntimeModelRow` while retaining exact registry/table-set assertions. The offline Controller fixture supplies an immutable model catalog through `load_runtime_models`, verifies the same factory instance, and keeps the forbidden database/external-effect creator and lifecycle assertions unchanged.
- On prior HEAD `e2de873f9402332441ae962284790b26af1ef313`, [CI run 52934763297](https://github.com/builacviet/agent-workflow/actions/runs/52934763297) passed PostgreSQL migration/integration/idempotence, frontend, and Compose smoke. Full pytest reported 14 failed / 3166 passed / 186 skipped, all 14 failures belonging to these two newly approved fixture files.
- Local command: `PYTHONPATH=src python -m pytest tests/e2e/test_pg_controller_once_e2e.py tests/unit/infrastructure/database/test_postgres_import_compatibility.py -q --tb=short --basetemp=.../sh-cfg-4-fixtures-12`: **88 passed, 5 failed**, exit 1. The local failures are three Windows Controller YAML/path configuration cases and two Windows symlink-privilege cases (`WinError 1314`); no assertions were removed or skipped. Linux hosted CI must validate the complete set.
- Changed-file Ruff lint/format checks and `git diff --check` passed. The total reviewed diff includes 32 paths: 28 original task paths and four test paths expressly approved by Owner in follow-up messages. No `tests/policy/**` or CI/workflow configuration was modified.
- Current exact published HEAD, hosted CI conclusion, and tested merge-ref proof are recorded in PR #380's description rather than inferred from historical runs in this file.
