# SH-REV-1 — Handoff

## Changed files
- `src/agent_workflow/application/review/bundle.py`: new frozen `AuthorizationEvidence` DTO (`source="task_db"`, `allow_protected_paths`, `approved_protected_paths`, `authorized_at`, `unapproved_protected_paths_touched`). `ReviewBundle.authorization_evidence` defaults to a fail-closed instance (Null Object), so existing constructors keep working. It is serialized as `authorization_evidence` in the bundle JSON.
- `src/agent_workflow/infrastructure/review/bundle_builder.py`: new `compute_authorization_evidence(...)`, wired into `build_and_stage`. It only uses the persisted Task DB record (`task.spec_json` `allowed_write_paths`, the optional persisted `allow_protected_paths` bool, and `context.events`). It does not use the `allowed_write_paths_by_task` override map, handoff text, PR comments, or the diff. The header's Dependencies line is updated.
- `docs/roles/worker-reviewer.md`: short addition telling the reviewer to check touched protected paths strictly against `authorization_evidence`, and not to escalate only because it has no Task DB access.
- `tests/unit/application/test_review_bundle_builder.py`: 7 new tests.

## Authorization derivation (no migration)
`allow_protected_paths` is not stored as its own column or key today. The create/update/resume use cases only save protected entries in `allowed_write_paths` when the Owner approves explicitly. So evidence is `allow=true` only when all of these hold:
1. An authorization event exists (`TASK_AUTHORIZED` / `TASK_QUEUED` / `LOCAL_AUTHORIZATION`). `authorized_at` is the latest such timestamp.
2. The persisted `allowed_write_paths` includes at least one protected path. These become `approved_protected_paths`.
3. The persisted `allow_protected_paths` key is not `false`. If the key exists but is not a bool, the build raises `CorruptedPersistenceDataError`.

Otherwise it fails closed: `allow=false`, no approved paths, and every touched protected path is listed as unapproved.

## AC coverage
- AC1: the DTO and builder wiring are done, and the JSON payload is asserted in a test.
- AC2: fail-closed cases are tested: flag false, missing authorization event, non-bool flag rejected, override map and description text ignored.
- AC3: docs updated.
- AC4: tests cover allow=true with approved paths (explicit and derived), allow=false, and missing metadata.

## Verification
- `python -m pytest -q tests/unit/application/test_review_bundle_builder.py tests/unit/application/review/test_run_review_pass.py tests/policy/test_prompt_instruction_injection.py tests/unit/notifications/test_owner_notifier.py tests/unit/infrastructure/test_tl_reviewer_runtime.py` → 107 passed.
- After formatting: `pytest -q tests/unit/application/test_review_bundle_builder.py tests/unit/domain/test_protected_paths.py` → 50 passed.
- `ruff check` / `ruff format --check` on the 3 changed Python files → pass (one file was reformatted).
- Not run: the full suite, PostgreSQL/Docker e2e.

## Notes
- `docs/roles/worker-reviewer.md` is a protected path. Per the DoD, Owner HIGH approval is required.

---
## Controller Verification
- Worker handoff SHA: d7c7b35e10cc27f27fbc77b7fe509c7f255cde4e
- Branch: task/SH-REV-1
- Tests: python -m pytest -q -- tests/policy/test_prompt_instruction_injection.py tests/unit/application/review/test_run_review_pass.py tests/unit/application/runtime/test_phase_telemetry.py tests/unit/application/test_dispatch_runtime_handoff_enhancements.py tests/unit/application/test_review_bundle_builder.py tests/unit/domain/test_protected_paths.py tests/unit/infrastructure/test_context_compiler.py tests/unit/infrastructure/test_tl_reviewer_runtime.py tests/unit/notifications/test_owner_notifier.py tests/unit/observability/test_error_logging_and_container_diagnostics.py: exit 0 in credential-free network-disabled test container
