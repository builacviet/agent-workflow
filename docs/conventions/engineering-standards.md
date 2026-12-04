# Engineering Quality Standards — Agent Workflow V1

**Scope:** Technical engineering and code-quality conventions, independent of the execution route. Manual DEVELOPMENT TL/Coder use this shared baseline; role onboarding, Notion, Commander, manual PR handoff and approval procedures live outside this document. A product runtime may consume these technical rules via its own configured instructions; do not import manual-development tools, roles or permissions into product execution. Database-specific rules are in the linked conventions. This document grants no execution authority.

## Authority and proportionality

Follow applicable authorized task scope and governing policy for the execution context; public contracts, merged code and domain/security invariants are binding. Escalate conflicts and protected changes. Use KISS, YAGNI, DRY and SOLID as practical heuristics: add an abstraction only for a demonstrated boundary, shared rule or maintainability benefit. Review findings need a concrete consequence, not pattern preference.

## Current repository-specific coding baseline

- Python 3.11+, type hints, explicit errors and small cohesive functions. Ruff pinned via `quality`; lint/format changed Python only during current staged rollout. Verify actual CI scope. Full-tree gates are a separate target.
- Reuse `AppConfig`, canonical enums/serialized values, existing GitHub/auth/API adapters and error policies. No new scattered env reads or redundant HTTP clients. Preserve MCP names/schema/auth, packaging, idempotency, exact SHA, two-round review and transaction semantics.
- Fail closed on missing auth, stale SHA, unexpected state or uncertain effects. Bound timeouts/retries (retry only safe idempotent operations), queues and subprocess argv; no interpolated shell commands, untrusted `shell=True`, secrets in logs or untrusted filesystem/mount access. Trusted Prepare/Publish alone owns GitHub App credentials; Code/Test has no credentials, live DB or Docker socket. Ambiguous publish stays BLOCKED for reconciliation, never automatic replay.
- PostgreSQL-only R2; source/CI evidence, not old docs, establishes behavior. See [current architecture](../architecture.md) for legacy retirement status. No unrelated refactors or runtime expansion.

## R2 layer, DI and file header contract

**Mandatory R2 convention:** apply to affected new/migrated R2 modules, entrypoints, wiring and layer boundaries; do not expand task scope.

| Layer | Owns | Does not own |
| --- | --- | --- |
| **Domain** | Pure entities, invariants, policies and errors | IO, ORM, transport, configuration |
| **Application** | Use Cases, DTOs, ports and business/transaction intent | Concrete PostgreSQL/HTTP/Docker adapters or framework handlers |
| **Infrastructure** | Implement ports: repositories, DB UoW, network/runtime adapters | Business eligibility or inbound request routing |
| **Composition / Dependencies** | Construct/inject Use Cases and infrastructure providers; manage scoped dependencies | Presentation adapters, inbound request parsing/handling, or invoking `UseCase.execute()` |
| **Interfaces / Presentation** | Own entrypoints/startup/shutdown, parse/validate transport request, obtain injected Use Case from explicit Composition factories, call `execute()`, map result/error | Creating concrete infrastructure/DB sessions or deciding business policy |
| **Worker / Trusted** | Isolated trusted Prepare/Publish actions | Owning Controller business policy or untrusted access to workflow DB |

**DI contract (five-part target):** In FastAPI, `get_register_user_use_case(session=Depends(get_db_session))` is a Composition provider: it **returns** a wired Use Case, and `register_user(..., use_case=Depends(get_register_user_use_case))` in Presentation calls `use_case.execute(...)`. FastAPI resolves `Depends` per request. Presentation owns application startup and registration. Composition **only constructs/injects dependencies and manages their scopes**; it must not construct or invoke Presentation handlers or invoke Use Cases. For CLI, Presentation selects modes, obtains scoped dependencies from explicit Composition factories and calls the injected Use Case directly. Interfaces may import explicit Composition factories, not concrete Infrastructure; Application and Domain must not depend on Composition or Presentation. Do not introduce redundant facade/DI layers just to mimic FastAPI.

**Controller/CLI conventions:** new executable launchers belong in the appropriate `interfaces/` transport package; feature-specific dependency assembly belongs in `composition/*_deps.py`. The Controller executable is `agent_workflow.interfaces.cli.controller` with mode-specific providers in Composition. The Webhook executable is `agent_workflow.interfaces.webhook.server`. It owns the HTTP server lifetime and receives the Use Case from the scoped Composition provider in `webhook_deps.py`. Neutral CLI parsing/config-file helpers stay under `interfaces/cli/`, not in a sibling feature-specific handler. CI-only modes must not eagerly import/initialize Dispatch or Worker. Load validated `AppConfig` at startup/DI boundaries for **new** code and inject it; old Interface env reads are separately tracked debt, not a mandate to refactor unrelated files.

**File header:** every **new or materially migrated R2 Python source module** within the task's scope starts with a module docstring containing `Layer:`, `Responsibility:`, `Dependencies:` before imports (after optional shebang/encoding). Use `Domain`, `Application`, `Infrastructure`, `Composition`, `Interfaces/CLI`, `Interfaces/MCP`, `Interfaces/Webhook` or `Worker/Trusted`. Example:

```python
"""Layer: Composition
Responsibility: Build a scoped RegisterUserUseCase.
Dependencies: Application contracts and Infrastructure adapters.
"""
```

Existing Bootstrap headers remain valid descriptions of transitional modules until migration. Headers describe actual ownership and **do not grant scope, suppress checks or prove correctness**. Do not add headers to unrelated legacy modules, tests or generated files. On review, inspect who constructs/injects vs. who calls `execute()`, imports and mode-specific initialization; use focused negative tests. Consult the [R2 blueprint](../architecture/r2-clean-architecture-blueprint.md) **only** when a task changes the target architecture; do not preload the full blueprint for routine coding.

## R2 validation and helper ownership

Applies to **new or materially changed R2 features within an approved task**. Reference patterns: [Owner's validation commit](https://github.com/builacviet/clean_arch_demo/commit/9828b2c6cf69d22ecd3b4ac81be2683f981f3fa1) and [helper/cross-domain commit](https://github.com/builacviet/clean_arch_demo/commit/c0e8674fa0c2a61aadd6236ff893c8975f7d5728). Adapt to Agent Workflow's `interfaces/`, PostgreSQL and existing security contracts; **do not copy demo features or force a new layer**.

| Boundary | MUST for affected R2 code |
| --- | --- |
| **Domain** | Entities/value objects and feature-specific pure Python validators enforce business invariants on creation and operations; raise defined Domain errors. Keep `domain/` free of Pydantic, SQLAlchemy, HTTP and I/O. Reuse canonical `StrEnum` for closed workflow states. |
| **Application** | Validate command prerequisites when invoked **directly**, before calling a repository, opening a UoW or triggering a side effect. Call Domain policies for business eligibility; never assume an MCP/API adapter already validated input. Use typed DTOs/ports rather than framework validation in core. |
| **Interfaces** (demo's Presentation) | At MCP/webhook/CLI entrypoints, validate input type, size, shape and format with Pydantic `Field`/`field_validator` or the existing framework's equivalent; normalize only when contract-safe. Map transport/domain failures to established errors. Do **not** reimplement Domain business rules here. |
| **Infrastructure** | Validate persisted values when converting to typed core DTOs; reject unknown enum values rather than coercing to a default. Translate persistence errors safely and preserve transaction/rollback/identity guarantees. |

**Verification:** For relevant changed behavior, test valid and invalid/blank/whitespace inputs, boundary lengths or malformed payloads, and invalid persisted states as applicable. Assert rejected commands **do not call repositories, commit, or trigger external effects**. For multi-domain writes, a Use Case coordinates Domain guards through its authorized UoW with **one transaction**; do not duplicate cross-domain rules or open independent commits. Keep existing MCP contract/security tests when interfaces change. Use `PASS / FAIL / N/A / NOT VERIFIED` evidence; a docs-only task does not require new Python tests.

**Helpers belong to their responsibility, not a generic root folder:** Keep feature-specific pure validators in `domain/<feature>/validators.py` or a value object; put truly reusable **pure** functions under `domain/shared/` only when justified; transport parsing/pagination helpers under `interfaces/<transport>/`; third-party integration helpers in `infrastructure/` behind an Application `Protocol` only if a dependency boundary needs one. **Do not create root-level `utils/`, `helpers/` or `common/`, empty packages or speculative `shared/utils.py`.** For complex read-only projections, flat typed DTOs with a narrow query/read port can avoid loading full Domain Entities; use this only when it simplifies the actual query.

No mandatory global CQRS rewrite, duplicate Domain/Interface checks or unapproved protected/public contract changes.

## PostgreSQL ORM and DTO conventions

For database changes, read and follow [canonical PostgreSQL ORM and DTO conventions](postgresql.md#postgresql-orm-and-dto-conventions).

## PostgreSQL Session, query and transaction ownership

For database changes, read and follow [canonical PostgreSQL Session, query and transaction ownership](postgresql.md#postgresql-session-query-and-transaction-ownership).

## Dev implementation and self-check

Review the affected diff, contracts, regression risks and technical verification against actual requirements. Reuse valid evidence; focused tests do not replace required final verification. Record actual commands, tested SHA, counts/skips and limitations; never infer passed checks from unobserved evidence. The applicable execution context owns publication, review and evidence-routing procedures; this technical baseline does not prescribe manual or product workflow.

## Product orchestration contracts (on demand)

Product Code/Test/Publish, QC, reviewer and approval-gate behavior is specified in the existing [V1 scope and gates](../v1-scope-and-gates.md), not in manual Coder onboarding.
