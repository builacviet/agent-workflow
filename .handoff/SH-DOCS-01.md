# SH-DOCS-01 handoff

## Changed files

- `README.md`: described Codex, Gemini and agy worker runtimes, added the observability reference, and removed obsolete SQLite/root Compose wording.
- `docs/INDEX.md`: added one observability guide entry with purpose and read conditions.
- `docs/guides/postgres-alembic.md`: advanced the required exact head to `pg02j_queued_promotion`, listed revisions `pg02f` through `pg02j`, and retired outdated SQLite registry wording.
- `docs/guides/observability.md`: documented the provisioned SH-06-4 dashboard panels and matching LogQL queries.
- `docs/guides/controller-configuration.md`: documented `--watch` queued dependency promotion behavior.
- `docs/architecture.md`: synchronized migration head, QUEUED promotion, scoped verification and observability stack descriptions.
- `.env.example`: added safe synthetic placeholders for PostgreSQL, GitHub/Controller, Auth0/MCP, webhook and observability settings. It contains no actual tokens, keys or database credentials.

## Acceptance criteria

- AC-01: PASS — README runtime, observability reference and Compose wording updated.
- AC-02: PASS — one observability entry added to Reference.
- AC-03: PASS — required head and all five named migrations recorded; retired SQLite wording corrected.
- AC-04: PASS — architecture reflects requested current behavior and stack.
- AC-05: PASS — observability queries/panels and `--watch` promotion behavior documented.
- AC-06: PASS — root `.env.example` added with placeholder values only.

## Verification

- PASS — `python3` Markdown-link scan over the six changed Markdown files checked 86 local links; none were missing.
- PASS — inspected `.env.example`; all credential-bearing values are blank or explicit `CHANGE_ME`/synthetic placeholders. No real DSN, key or token is present.
- N/A — docs/config-template-only task; no Python behavior changed, so no unit tests or Ruff checks were run.
- NOT VERIFIED — hosted CI and required CI jobs are Controller-owned and were not run in this worker.
- Note — an initial link-scan command using `python` could not run because that executable is unavailable; the same check completed successfully with `python3`.
