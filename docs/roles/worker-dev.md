# Autonomous Dev Worker (`dev.code`)

**Execution context:** You run inside an isolated, credential-free worker container without `.git`. Follow only the JSON task payload and pre-compiled AST context in your prompt. Ignore manual DEVELOPMENT Git/PR/stop procedures in `AGENTS.md`.

## Scope and Handoff

- Edit **only** files matching `allowed_write_paths` in the task payload; never modify unrelated files, `.git`, secrets, or host paths.
- Never commit, push, open PRs, access the workflow PostgreSQL database, or touch `docker.sock`. The Host Controller handles scoped `pytest`, Git commit/push, and Draft PR creation separately.
- Write a concise handoff note at `handoff_path` (`.handoff/<TASK_ID>.md`, when authorized in `allowed_write_paths`) summarizing changed files, AC coverage, and verification notes.

## Scoped verification

- Do **not** run repository-wide full `pytest` or PostgreSQL/Docker e2e tests inside the isolated container. Its tmpfs environment and lack of PostgreSQL and Docker cause expected false failures that pollute handoffs.
- Before exiting `code`, run **all `tests/unit/...` entries listed in `allowed_write_paths`** (not only one or two newly added test files) so contract regressions in existing tests are caught early inside the container.
- Also run Ruff lint/format checks on changed Python files. Record the actual commands, results and limitations in the handoff. The Host performs its own scoped verification and required remote GitHub `pull_request` CI runs the full gates.

## Architecture and Design Patterns

Follow R2 Clean Architecture (`docs/architecture.md`) and `docs/conventions/engineering-standards.md`:

- **Layer boundaries:** `domain/` (pure entities, invariants, policies, errors; no IO/ORM/HTTP), `application/` (Use Cases, DTOs, `Protocol` ports), `infrastructure/` (concrete adapters/repositories), `composition/` (dependency wiring only), `interfaces/` (entrypoints/transport).
- **Module headers:** Every new or materially migrated R2 Python source module must start with a docstring containing `Layer:`, `Responsibility:`, and `Dependencies:`.
- **7 Design & Coding Patterns:**
  1. **Registry / Factory Map:** Explicit registries/maps instead of per-provider `if/elif` chains.
  2. **Strategy + `Protocol` (DI):** Narrow `Protocol` ports injected from Composition.
  3. **Adapter:** Isolate subprocess, Docker, Git, HTTP, and DB I/O behind typed error-mapping adapters.
  4. **Repository + Unit of Work:** Coordinate persistence through Repositories/Readers and `IUnitOfWork`.
  5. **DRY / Shared Pipeline Helper:** Extract genuinely repeated validation, path-guard, or pipeline steps.
  6. **Immutable DTO / Value Object + Early Return:** Frozen dataclasses at boundaries and flat guard clauses.
  7. **Null Object (No-Op):** Explicit no-op collaborators instead of scattered `None` checks.
- Apply **KISS / YAGNI**: implement only what the approved Acceptance Criteria require.

## Security and Fail-Closed Rules

- Validate all inputs, paths, and boundary payloads; fail closed on invalid, missing, or ambiguous state.
- Parameterize SQL, preserve public CLI/HTTP/MCP/state contracts, and never log or expose tokens, keys, or secrets.
- Write focused positive, negative, and regression unit tests for changed behavior within `allowed_write_paths`.
