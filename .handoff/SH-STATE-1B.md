# Handoff — SH-STATE-1B

## Changed Files

- `frontend/src/utils/status.ts`
  - Updated `KanbanColumnId` and `KANBAN_COLUMNS` to the 8-column order: `DRAFT -> QUEUED -> READY -> IN_PROGRESS -> IN_REVIEW -> APPROVED -> BLOCKED -> MERGED`.
  - Updated `mapStatusToColumn` using a lookup map: `AWAITING_HANDOFF`/`READY -> READY`, `IN_PROGRESS`/`CHANGES_REQUESTED -> IN_PROGRESS`, `READY_IN_REVIEW`/`IN_REVIEW`/`REVIEWING -> IN_REVIEW`, `BLOCKED`/`PRE_PUBLISH_BLOCKED`/`ESCALATED -> BLOCKED`, `CANCELLED -> null`.
  - Updated `StatusStyle` and `getStatusStyle` with normalized `label` and distinct, consistent colors for `READY` (sky), `IN_PROGRESS` (indigo), `BLOCKED` (red), `ESCALATED` (orange), `APPROVED` (teal), `MERGED` (emerald), `QUEUED` (blue), `DRAFT` (gray), and review/changes-requested states (amber).
  - Added `canReopenTask(status, completedReviewRounds, maxReviewRounds)` allowing reopen for `BLOCKED`/`PRE_PUBLISH_BLOCKED` and for `ESCALATED` when `completedReviewRounds < maxReviewRounds`.
- `frontend/src/components/StatusBadge.tsx`
  - Rendered `style.label` with `whitespace-nowrap` for consistent, single-line badge display.
- `frontend/src/components/KanbanBoard.tsx`
  - Updated board grid from `grid-cols-7` (`min-w-[1330px]`) to `grid-cols-8` (`min-w-[1520px]`).
  - Added `shrink-0 whitespace-nowrap` to `task.task_id` on Kanban cards so task IDs do not wrap onto 2 lines.
- `frontend/src/components/TaskDetailView.tsx`
  - Gated Reopen UI with `canReopenTask(task.status, task.completed_review_rounds, task.max_review_rounds)` and displayed an explicit unavailable message when all review rounds are exhausted.
  - Added `actionSuccess` feedback banner after reopening a task to `DRAFT`, and reset action/form state when `taskId` changes.
- `frontend/src/utils/status.test.ts`
  - Added 32 unit test assertions covering `KANBAN_COLUMNS`, `mapStatusToColumn`, `getStatusStyle`, `isBlockedStatus`, and `canReopenTask`.

## Acceptance Criteria Coverage

1. **AC1 (8-column Kanban & mapping):** Covered in `frontend/src/utils/status.ts` and `frontend/src/components/KanbanBoard.tsx` (`grid-cols-8`).
2. **AC2 (StatusBadge / status.ts labels & colors):** Covered in `frontend/src/utils/status.ts` and `frontend/src/components/StatusBadge.tsx`.
3. **AC3 (Reopen UX & DRAFT feedback):** Covered in `frontend/src/utils/status.ts` (`canReopenTask`) and `frontend/src/components/TaskDetailView.tsx`.
4. **AC4 (`whitespace-nowrap` on `task_id`):** Covered in `frontend/src/components/KanbanBoard.tsx`.
5. **AC5 (Verification):** Unit tests ran locally; `tsc --noEmit` / `vite build` / CI 4/4 gates are deferred to Host/CI.

## Verification

- `node --experimental-strip-types /workspace/frontend/src/utils/status.test.ts` -> **PASS** (`status.test.ts: 32 assertions passed`).
- `tsc --noEmit` / `npm run build` -> **NOT VERIFIED** in container (`frontend/node_modules` is not installed in this isolated offline worker container; Host/GitHub `frontend` CI job runs `npm ci && npx tsc --noEmit && npm run build`).

---
## Controller Verification
- Worker handoff SHA: 8171af1ed0108baab8a133d66615403dc0e52a5a
- Branch: task/SH-STATE-1B
- Tests: python -m pytest -q -- tests/test_architecture_boundary.py: exit 0 in credential-free network-disabled test container
