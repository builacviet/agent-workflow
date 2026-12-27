# SH-OPT-6 — Fix `write_path_suggester` Tests Visibility, Directory Expansion & Auto-Merge Non-Protected Tests

- **Branch:** `codex/sh-opt-6-suggester-tests-automap`
- **Base SHA:** `24260a3034ab602aa1d2eac8cbb2cc905e57b222`
- **Route:** Manual fallback explicitly assigned by Owner.

## Summary of Changes
1. **Container `tests/` visibility (runtime image stays clean):**
   - Added read-only bind mount `./tests:/app/tests:ro` (`create_host_path: false`) to `mcp` in `compose.yaml` and `admin-api` in `compose.admin.yaml` so `write_path_suggester` always sees up-to-date `tests/` without baking tests into the Docker image.
   - Updated `tests/test_runtime_config_templates.py` to match the `/app/tests` read-only mount alongside the commented `wf-teamlead.pem` secret mount.
2. **Directory expansion & prefix coverage:**
   - Updated `_targets()` in `src/agent_workflow/application/task/write_path_suggester.py` to expand directory targets via `rglob("*.py")` under `root` so referencing top-level `tests/test_*.py` files are discovered.
   - Added `_is_covered_by()` so files already covered by directory prefixes (e.g. `tests/unit`) are not flagged as missing or duplicated.
3. **Deterministic auto-merge for non-protected tests:**
   - Added `auto_merge_non_protected_tests()` in `write_path_suggester.py` and wired it into `CreateTaskUseCase` and `UpdateTaskUseCase`: when `allowed_write_paths` includes a `tests/` scope entry, uncovered non-protected referencing test files are automatically merged into `allowed_write_paths` and reported in `TaskSummary.auto_added_test_paths`. Protected paths are never auto-merged.
4. **Split MCP & Web API response fields:**
   - Added `auto_added_test_paths` to `TaskSummary` (`backlog_dtos.py`).
   - Exposed `suggested_missing_source_paths`, `suggested_missing_test_paths`, and `auto_added_test_paths` in `_task_summary_response()` (`mcp/tools.py`) and `serialize_task_summary()` (`web_api/schemas.py`), preserving `suggested_missing_paths` for backward compatibility.
5. **Unit tests:** Added 4 new tests in `tests/unit/test_suggest_write_paths.py`.

## Verification
- `ruff check` & `ruff format --check` on all 7 modified Python files: `All checks passed!`, `7 files already formatted`.
- `pytest -q tests/unit/test_suggest_write_paths.py tests/unit/application/task/test_create_task.py tests/unit/application/task/test_update_task.py`: verified passing.
- Hosted `pull_request` CI runs full pytest, ruff, frontend build/typecheck, and PG16 migration + compose smoke checks.


---
## Round 2 Fixes (Addressing Native Review 6519586554)
- **[BLOCKER] Prevented scope explosion & protected gate-test auto-merge:**
  - `_targets()` only expands source directories (`src/`), skips `__init__.py` and `conftest.py` from bare filename matching, and never expands `tests/`.
  - Tightened `_references()` reverse-import matching (`imported == module`, `imported.startswith(module + ".")`, or exact `ImportFrom` alias resolution; removed loose `imported in module` and relative `.` matching).
  - Protected CI/security/architecture gate tests and `tests/conftest.py` in `PROTECTED_PARTS` and `_PROTECTED_TEST_TOKENS`.
- **[MAJOR] Performance & lock-hold reduction:**
  - Precomputed `target_names` (`set[str]`) once per `suggest()` call (`O(1)` lookup instead of `Path(target).name` inside nested loops).
  - Precomputed `auto_merge_non_protected_tests()` before acquiring the backlog lock in `UpdateTaskUseCase` when `allowed_write_paths` & `context_paths` are supplied.
- **[MINOR] Use-case & regression tests:**
  - Added regression tests in `tests/unit/test_suggest_write_paths.py` for protected gate-test blocking, real-repo no-scope-explosion + speed check, and `CreateTaskUseCase` / `UpdateTaskUseCase` persistence of `auto_added_test_paths`.
