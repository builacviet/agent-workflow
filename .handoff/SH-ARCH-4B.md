# SH-ARCH-4B Handoff

## Summary

Exposed structured `error_info` on Web Admin API task detail responses for `BLOCKED`, `PRE_PUBLISH_BLOCKED`, and `ESCALATED` tasks, and rendered an **Error Callout Card** in `TaskDetailView` with error code badge, category, title, description, recommended action shortcut button, and collapsed-by-default raw detail toggle.

- **Task:** `SH-ARCH-4B`
- **Base SHA:** `7944698`
- **Branch:** `codex/sh-arch-4b`
- **Repository:** `builacviet/agent-workflow`
- **Publication:** Draft PR against `main` via `builacviet-wfc-coder[bot]`

## Changes

- `src/agent_workflow/interfaces/web_api/schemas.py`
  - Imported `ERROR_CATALOG`, `ErrorSpec`, `WorkflowErrorCode`, and `classify_error_detail` directly from `agent_workflow.contracts.error_codes` (without modifying `src/agent_workflow/contracts/__init__.py` or duplicating catalogs).
  - Added `_resolve_error_spec(...)` and `build_error_info(...)` returning `{ code, category, title, description, recommended_action, raw_detail } | null` for `BLOCKED` / `PRE_PUBLISH_BLOCKED` / `ESCALATED` tasks, prioritizing:
    1. Persisted `latest_dispatch.error_code` (when present on the dispatch object and valid in `WorkflowErrorCode`)
    2. Recent `task_events` action matching `CI_REPAIR_LIMIT_EXCEEDED` or `REVIEW_ROUNDS_EXHAUSTED`
    3. `ESCALATED` status with `completed_review_rounds >= max_review_rounds` → `REVIEW_ROUNDS_EXHAUSTED`
    4. `classify_error_detail(raw_detail)` fallback for legacy `NULL` rows
  - Redacts `raw_detail` via `sanitize_log_text(..., max_length=1000)`.
  - Updated `serialize_task_detail(detail, *, task_events=())` to include `error_info`.
- `src/agent_workflow/interfaces/web_api/app.py`
  - In `GET /api/tasks/{task_id}`, fetches `backend.list_task_events(since_event_id=0, limit=500)` only when the task status is `BLOCKED`, `PRE_PUBLISH_BLOCKED`, or `ESCALATED` (degrading gracefully on persistence/read errors) and passes `task_events` into `serialize_task_detail(...)`.
- `frontend/src/types/api.ts`
  - Added optional `error_code?: string | null` on `DispatchBannerDetail`.
  - Added `TaskErrorInfo` interface and `error_info: TaskErrorInfo | null` on `TaskDetail`.
- `frontend/src/App.tsx`
  - Passed `onNavigateAgents={() => handleNavigate('agents')}` to `TaskDetailView`.
- `frontend/src/components/TaskDetailView.tsx`
  - Added `getRecommendedAction(code)` mapping error codes to direct action shortcuts:
    - `PUBLISH_TRANSIENT_FAILED` → Smart Resume (`retry_publish`)
    - `REVIEW_ROUNDS_EXHAUSTED` → Smart Resume (`extra_review_round`, available even when `completed_review_rounds >= max_review_rounds`)
    - `DYNAMIC_AGENT_UNKNOWN`, `PRE_LAUNCH_CONFIG_ERROR` → **Agents & Routing**
    - `ORPHAN_DISPATCH_EXPIRED` → **Reopen Task**
    - All other codes → Smart Resume (`resume_code`)
  - Rendered **Error Callout Card** with `code` badge, `category` pill, dispatch role/phase/round pill, `title`, `description`, `recommended_action`, shortcut button, and collapsed-by-default **Raw detail** toggle.
- `tests/unit/interfaces/web_api/test_web_api.py`
  - Added `test_task_detail_error_info_resolution` covering: normal `DRAFT` task (`error_info: None`), persisted `error_code` precedence, legacy `NULL` fallback with secret redaction, `CI_REPAIR_LIMIT_EXCEEDED` from `task_events`, and `ESCALATED` review rounds exhausted → `REVIEW_ROUNDS_EXHAUSTED`.

## AC Coverage

- **AC-01 (Web Admin API):** Implemented in `schemas.py` and `app.py`. Note: `src/agent_workflow/composition/web_api_deps.py` is outside `allowed_write_paths` for `SH-ARCH-4B`, so `DispatchBannerDetail` there was not edited to select `agent_dispatches.error_code` directly from PostgreSQL; `schemas.py` reads `getattr(latest_dispatch, "error_code", None)` and falls back to `task_events` / `classify_error_detail(detail)` cleanly.
- **AC-02 (Web Admin UI):** Implemented in `frontend/src/types/api.ts`, `frontend/src/App.tsx`, and `frontend/src/components/TaskDetailView.tsx`.
- **AC-03 (Tests & Build):** Unit tests, policy tests, Ruff check/format, and frontend TypeScript/Vite build all passed locally.

## Verification

| Check | Command | Result |
| --- | --- | --- |
| Policy + Web API tests | `PYTHONPATH=src python -m pytest -q tests/policy tests/unit/interfaces/web_api/test_web_api.py` | PASS (`264 passed, 1 skipped`, exit 0) |
| Ruff check | `python -m ruff check src/agent_workflow/interfaces/web_api/schemas.py src/agent_workflow/interfaces/web_api/app.py tests/unit/interfaces/web_api/test_web_api.py` | PASS (exit 0) |
| Ruff format | `python -m ruff format --check src/agent_workflow/interfaces/web_api/schemas.py src/agent_workflow/interfaces/web_api/app.py tests/unit/interfaces/web_api/test_web_api.py` | PASS (exit 0) |
| Frontend build & typecheck | `cd frontend && npm ci --no-audit --no-fund && npm run build` | PASS (`tsc --noEmit && vite build`, exit 0) |
| Full pytest & PG16 suites | Hosted `pull_request` CI | Pending after Draft PR open |

## Open Follow-up Note

- A narrow follow-up touching `src/agent_workflow/composition/web_api_deps.py` (outside `SH-ARCH-4B` `allowed_write_paths`) can add `error_code: str | None = None` to `DispatchBannerDetail` and map `dispatch_row.error_code` in `_read_task_detail` so PostgreSQL-persisted `error_code` flows through end-to-end without relying on `task_events` or `classify_error_detail`.
