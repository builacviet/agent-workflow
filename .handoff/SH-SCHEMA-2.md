# SH-SCHEMA-2 handoff

Implemented shared strict persistence schemas and routed the eight requested adapters through them. No migrations or protected files were edited. No Git, publication, workflow DB, Docker, or live PostgreSQL operations were performed.

## Changed files

- `src/agent_workflow/infrastructure/database/json_schemas.py`: canonical compact/sorted encoders and strict decoders for event metadata objects, resolution maps, exact submitted-review/finding objects, allowed-model arrays, and supported-effort arrays. Rejects duplicate keys, malformed JSON, non-finite numbers, coercion, unexpected submission/finding keys, missing fields, and invalid enum/container/entry types. Provides compatibility validators for the two existing text evidence contracts.
- `src/agent_workflow/infrastructure/database/readers/dynamic_config_reader.py`: shared array decoding; retains corruption error translation and Domain validation.
- `src/agent_workflow/infrastructure/database/repositories/dynamic_config_repository.py`: shared array encoding, including validation before runtime-model lookup/write.
- `src/agent_workflow/infrastructure/database/repositories/review_writes.py`: validates submitted payload on read/write while preserving exact idempotency text; validates evidence before writes; shared event/resolution encoding.
- `src/agent_workflow/infrastructure/database/repositories/review_repository.py`: shared resolution/evidence/event validation while preserving DTO string contracts.
- `src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py`: shared event metadata and telemetry encoding.
- `src/agent_workflow/infrastructure/database/repositories/task_backlog_repository.py`: shared event metadata encoding.
- `src/agent_workflow/infrastructure/database/repositories/ci_state_repository.py`: shared event metadata encoding.
- `src/agent_workflow/infrastructure/database/repositories/task_handoff.py`: shared event encoding/decoding, validates event metadata before writes; replaces task-metadata parsing with the existing canonical task decoder.
- `tests/unit/infrastructure/database/test_json_column_schemas.py`: round-trip/exact-shape, negative, compatibility, real Application idempotency serialization, corruption translation, and rejection-before-write tests.
- `.handoff/SH-SCHEMA-2.md`: this note.

## AC coverage and compatibility limitation

- PASS: Strict JSON schemas and adapter routing for the five columns that actually store JSON. Event metadata has an extensible JSON object schema because existing event actions have different metadata fields; submitted review/finding objects forbid extras and require all canonical fields.
- PARTIAL / clarification needed for literal AC1/AC3 wording: `reviews.verification_evidence` currently stores opaque text (`unverified`, imported/verified evidence text); `agent_execution_evidence.inference_telemetry` stores the literal `UNVERIFIED`. They do not currently store JSON. Existing Application code, admin-seed writers outside the allowed paths, and runtime contracts establish those formats. Helpers preserve these formats, reject invalid types/blank evidence and unsupported telemetry, and tests explicitly cover them. They intentionally do not reject arbitrary nonempty evidence text as invalid JSON. Converting these columns to JSON would change the persisted/public contracts and contradict the no-migration/preserve-valid-payload requirements. This discrepancy was raised with the caller; no response was received before handoff. Controller/TL should resolve this before claiming every AC is satisfied.
- PASS: All eight named adapters use shared helpers; no remaining ad-hoc `json.loads`/`json.dumps` in those files.
- PASS: Only allowed files edited; zero schema migrations or protected-path edits.

## Verification

Final commands (the shell variable contains all ten changed Python files listed above):

```sh
changed_python='src/agent_workflow/infrastructure/database/json_schemas.py src/agent_workflow/infrastructure/database/readers/dynamic_config_reader.py src/agent_workflow/infrastructure/database/repositories/ci_state_repository.py src/agent_workflow/infrastructure/database/repositories/dispatch_ledger.py src/agent_workflow/infrastructure/database/repositories/dynamic_config_repository.py src/agent_workflow/infrastructure/database/repositories/review_repository.py src/agent_workflow/infrastructure/database/repositories/review_writes.py src/agent_workflow/infrastructure/database/repositories/task_backlog_repository.py src/agent_workflow/infrastructure/database/repositories/task_handoff.py tests/unit/infrastructure/database/test_json_column_schemas.py'
/opt/testenv/bin/ruff check $changed_python
/opt/testenv/bin/ruff format --check $changed_python
/opt/testenv/bin/python -m pytest tests/unit/infrastructure/database/test_json_column_schemas.py -q
```

- PASS: Ruff 0.17.0 lint, all checks passed.
- PASS: Ruff formatting, 10 files already formatted.
- PASS: pytest, **168 passed**, zero skips (2.82s final run).
- During development, an initial pytest collection failed from duplicate parametrization; corrected before the successful runs. An initial final-format check required one formatting fix; corrected and rerun green.
- Tested artifact: final worker filesystem based on supplied base `d55c28e54adee5ee0bbb95154fdbefaca47fa4a5`. Exact resulting HEAD is N/A: this worker has no `.git`; Controller owns commit and exact-HEAD validation.
- NOT VERIFIED: PostgreSQL integration/e2e, unchanged test files, full suite, remote CI, final PR HEAD. These are Controller responsibilities; only the created test file was run here.

---
## Controller Verification
- Worker handoff SHA: d55c28e54adee5ee0bbb95154fdbefaca47fa4a5
- Branch: task/SH-SCHEMA-2
- Tests: python -m pytest -q -- tests/integration/postgres/test_get_review_context.py tests/integration/postgres/test_pg_ci_auto_repair.py tests/integration/postgres/test_pg_ci_state.py tests/integration/postgres/test_pg_controller_composition.py tests/integration/postgres/test_pg_dispatch_adapter.py tests/integration/postgres/test_pg_dispatch_ledger.py tests/integration/postgres/test_pg_migrations.py tests/integration/postgres/test_pg_worker_wiring.py tests/integration/postgres/test_pg_workflow_adapter.py tests/unit/application/review/test_review_writes.py tests/unit/contracts/test_error_codes.py tests/unit/domain/task/test_task_metadata_schema.py tests/unit/infrastructure/database/test_ci_error_translation.py tests/unit/infrastructure/database/test_ci_queued_promotion.py tests/unit/infrastructure/database/test_json_column_schemas.py tests/unit/infrastructure/database/test_postgres_import_compatibility.py tests/unit/infrastructure/runtime/test_dynamic_config.py tests/unit/infrastructure/runtime/test_dynamic_dispatch_resolution.py tests/unit/interfaces/test_mcp_reopen_blocked_task.py tests/unit/interfaces/test_mcp_task_backlog.py: exit 0 in credential-free network-disabled test container
